import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from harmonify import config, messages
from harmonify.agent.hmfy.locks import lock

from test_toolchain import fake_jdk


def write_config(**values):
    (config.config_dir() / "config.json").write_text(json.dumps(values))


def test_config_dir_env_and_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", "~/cfg")
    assert config.config_dir() == tmp_path / "home/cfg"
    monkeypatch.delenv("HARMONIFY_CONFIG_DIR")
    assert config.config_dir() == (config.windows_root() / "settings" if os.name == "nt" else tmp_path / "home/.harmonify")
    for bad in ("relative/cfg", "~nosuchuser_hmfy/cfg"):
        monkeypatch.setenv("HARMONIFY_CONFIG_DIR", bad)
        with pytest.raises(SystemExit, match="absolute"):
            config.config_dir()


@pytest.mark.posix  # mode bits; Windows: test_windows_private_dir
def test_private_dir_refuses_shared(tmp_path):
    new = config.private_dir(tmp_path / "a/new")
    assert stat.S_IMODE(new.stat().st_mode) == 0o700
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    with pytest.raises(SystemExit, match="not writable by others"):
        config.private_dir(shared)
    shared.chmod(0o755)  # what ~/.harmonify is today
    assert config.private_dir(shared) == shared
    (tmp_path / "f").touch()  # a file above it: a clear refusal naming the file, never a traceback
    with pytest.raises(SystemExit, match="f is not a folder"):
        config.private_dir(tmp_path / "f/cfg")
    (link := tmp_path / "link").symlink_to(new)  # a link to a private folder: refused where an AI could swap one in
    with pytest.raises(SystemExit, match="link is not a folder"):
        config.private_dir(link, own=True, refuse_link=True)
    # an account whose umask lets its group write (Debian and Ubuntu set accounts up with 002): a folder made above
    # a private one is never group-writable, so harmonify doesn't refuse it at its next look; and the signing folder,
    # first made as the folder above its keys, is private itself, so doctor's folders check passes it
    from harmonify import doctor, signing

    old = os.umask(0o002)
    try:
        deep = config.private_dir(tmp_path / "u/above/new")
        assert stat.S_IMODE(deep.stat().st_mode) == 0o700 and not deep.parent.stat().st_mode & 0o022
        assert config.private_dir(deep.parent) == deep.parent
        config.config_dir()
        signing._folder("keys")
        assert stat.S_IMODE(signing.signing_dir().stat().st_mode) == 0o700 and signing._folder() == signing.signing_dir()
        assert [line.mark for line in doctor._folders()][0] == "ok"
        # a link to nowhere above the folder: the folder text as always, never a traceback
        (tmp_path / "nowhere").symlink_to(tmp_path / "gone")
        with pytest.raises(SystemExit, match="is not a folder"):
            config.private_dir(tmp_path / "nowhere/in/it")
        assert not (tmp_path / "gone").exists()
        # a folder above it that vanished after it was seen: refused too, never made again as the umask says
        seen = os.path.lexists
        try:
            os.path.lexists = lambda q: True
            with pytest.raises(SystemExit, match="is not a folder"):
                config.private_dir(tmp_path / "vanished/x")
        finally:
            os.path.lexists = seen
        assert not (tmp_path / "vanished").exists()
    finally:
        os.umask(old)
    # a folder an older version left writable by the group is refused as it always was, with the command to run
    loose = signing.signing_dir()
    loose.chmod(0o775)
    with pytest.raises(SystemExit, match="chmod go-w"):
        signing._folder()
    assert stat.S_IMODE(loose.stat().st_mode) == 0o775


@pytest.mark.posix  # mode bits; Windows' refusal is private_dir's (test_windows_private_dir)
def test_a_migrations_folder_others_can_open_is_refused(tmp_path):
    """An existing migrations folder other users can open, even read only, is refused; a private one is taken."""
    from harmonify import doctor

    shared = tmp_path / "Projects"
    shared.mkdir()
    shared.chmod(0o750)
    with pytest.raises(SystemExit, match="Other users on this computer can open"):
        config._check_migrations(str(shared))
    write_config(migrations_dir=str(shared))
    assert [line.mark for line in doctor._migrations()][0] == "fail"
    shared.chmod(0o700)
    assert config._check_migrations(str(shared)) == str(shared) and doctor._migrations()[0].mark == "ok"


@pytest.mark.windows
def test_windows_private_dir(tmp_path, monkeypatch):
    """Under a folder every signed-in account may write to: a new folder ends private, an empty one is made private,
    and a user's folder with something in it is refused with its access list untouched (never re-permissioned)."""
    from harmonify.system import win32

    if win32.elevated():  # an administrator's new folders belong to Administrators, so they never end private
        pytest.skip("folder rights differ in an administrator process, which harmonify refuses to run in")
    shared = tmp_path / "shared"
    shared.mkdir()
    subprocess.run(["icacls", str(shared), "/grant", "*S-1-5-11:(OI)(CI)M"], check=True, capture_output=True)
    new = config.private_dir(shared / "a" / "new")
    assert win32.is_private(new) and not win32.is_private(shared / "a")  # only the folder asked for
    assert win32.security(config.private_dir(new / "made"))[1]  # made by harmonify: its own list, even under new
    inherited = new / "inherited"  # a user's folder, private only through what it inherits from new
    inherited.mkdir()
    (inherited / "notes.txt").write_text("x")
    before = win32.security(inherited)
    assert not before[1] and config.private_dir(inherited) == inherited and win32.security(inherited) == before
    (shared / "empty").mkdir()
    assert win32.is_private(config.private_dir(shared / "empty"))
    mine = shared / "mine"
    mine.mkdir()
    (mine / "notes.txt").write_text("x")
    before = win32.security(mine)
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(mine)
    assert e.value.key == "config.open_folder.windows" and win32.security(mine) == before
    assert win32.is_private(config.private_dir(mine, own=True))  # one of harmonify's own: made private

    def denied(path):  # another account's private folder: its rights can't even be read
        raise PermissionError(13, "Access is denied", str(path), 5)

    monkeypatch.setattr(win32, "security", denied)
    monkeypatch.setattr(win32, "is_private", denied)
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(mine, own=True)
    assert e.value.key == "config.not_private.windows"


@pytest.mark.windows
def test_windows_serials_never_share_a_lock_file():
    """':' would make an NTFS stream name; its stand-in is a character no serial holds."""
    names = {config.lock_name("hmos-phone", s) for s in ("127.0.0.1:5555", "127.0.0.1_5555", "127.0.0.1-5555",
                                                         "127.0.0.1.5555")}
    assert len(names) == 4 and not any(":" in n for n in names)
    with lock(config.lock_file(config.lock_name("hmos-phone", "127.0.0.1:5555")), "a"):
        with lock(config.lock_file(config.lock_name("hmos-phone", "127.0.0.1:5556")), "b", wait=0):
            pass


def test_marker_only_in_a_folder_harmonify_made(tmp_path, monkeypatch):
    """The settings folder harmonify makes gets its marker; a folder that already existed (a user's, named by
    HARMONIFY_CONFIG_DIR) never does, so uninstall can never take it for one of harmonify's."""
    from harmonify.system import files

    assert files.marked(config.config_dir()) == "settings"
    users = tmp_path / "users-own"
    users.mkdir(mode=0o700)
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(users))
    config.config_dir()
    assert files.marked(users) is None and not (users / files.MARKER).exists()


def test_tool_folder_made_first_for_adb_is_marked(tmp_path):
    """The tool folder can be made first by harmonify's adb (its home lives there): marked, so uninstall deletes it."""
    from harmonify.system import files
    from harmonify.toolchain import android_sdk

    if (root := config.windows_root()) is None:
        tools = tmp_path / "tools"
        config.set_value("tools_dir", str(tools))
    else:  # Windows: always the root's
        tools = root / "tools"
    android_sdk.made_home()
    assert files.marked(tools) == "tools"


@pytest.mark.parametrize("text", ["{bad", "[]", '{"java_home": 1}'])
def test_value_errors(text):
    (config.config_dir() / "config.json").write_text(text)
    with pytest.raises(SystemExit) as e:
        config.java_home()
    assert "config.json" in str(e.value)  # a broken file is about the file, a wrong value names its key
    assert ("java_home" in str(e.value)) == (text == '{"java_home": 1}')


def test_finder_order(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(SystemExit, match="java_home"):
        config.java_home()
    assert config.android_sdk_dir() is None
    (home / "jdk-21").mkdir(parents=True)
    assert config.java_home() == home / "jdk-21"
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "missing"))  # must exist to count
    assert config.java_home() == home / "jdk-21"
    monkeypatch.setenv("JAVA_HOME", str(tmp_path))
    assert config.java_home() == tmp_path
    write_config(java_home="~/my-jdk")  # set: need not exist
    assert config.java_home() == home / "my-jdk"
    write_config(java_home="jdk")
    with pytest.raises(SystemExit, match="absolute"):
        config.java_home()


def test_rule_paths_refused(tmp_path):
    write_config(harmonyos_tools_dir="/a/sdk*")
    with pytest.raises(SystemExit, match="harmonyos_tools_dir"):
        config.harmonyos_tools_dir()
    jdk = fake_jdk(tmp_path / "Program Files (x86)/jdk", 21)
    write_config(java_home=str(jdk))
    assert config.java_home() == jdk


def test_serial_charset():
    for ok in ("HMTEST0000000001", "127.0.0.1:5555", "emulator-5580"):
        assert config.check_serial(ok) == ok
    for bad in ("a/b", "x;y", "..", "-s", ""):
        with pytest.raises(SystemExit):
            config.check_serial(bad)


def test_isolated_from_real_config_dir():
    """conftest points every test at a tmp folder: a test must never overwrite the user's signing setup."""
    assert not config.config_dir().is_relative_to(Path.home() / ".harmonify")


WRITER = """
import os, sys, time
from harmonify import config
key, a, b, go = sys.argv[1:]
while not os.path.exists(go):  # both start together, or the first may finish before the second starts
    time.sleep(0.001)
for i in range(50):
    config.set_value(key, a if i % 2 else b)
    config.update(lambda data: data.update({f"{key}-{i}": i}))  # a lost update leaves a gap for good
"""


def test_two_writers_lose_nothing(tmp_path):
    """An unlocked read-modify-write drops the other process's change: each round adds a key, so any loss shows."""
    go = tmp_path / "go"
    procs = [subprocess.Popen([sys.executable, "-c", WRITER, *args, str(go)])  # settings every OS can change
             for args in (("language", "zh", "en"), ("claude_effort", "high", "low"))]
    time.sleep(1)
    go.touch()
    assert [p.wait(timeout=120) for p in procs] == [0, 0]
    data = json.loads(config.config_file().read_text())
    rounds = {f"{k}-{i}": i for k in ("language", "claude_effort") for i in range(50)}
    assert data == {"language": "zh", "claude_effort": "high"} | rounds


def test_failed_write_changes_nothing(monkeypatch):
    write_config(language="en", from_a_newer_harmonify="kept")
    before = config.config_file().read_bytes()

    def fail(*_):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            config.set_value("language", "zh")
    assert config.config_file().read_bytes() == before
    assert sorted(p.name for p in config.config_dir().iterdir()) == [".harmonify-folder", "config.json", "locks"]  # no temp
    config.set_value("language", "zh")
    assert json.loads(config.config_file().read_text()) == {"language": "zh", "from_a_newer_harmonify": "kept"}


def test_refused_while_running(tmp_path):
    tools = tmp_path / "tools"
    (tools / "sdk/default").mkdir(parents=True)
    with lock(config.lock_file(config.SHARED_LOCK), "create X"):  # a tool-using command, no migration's run
        with pytest.raises(config.ConfigError, match=f"pid {os.getpid()}"):
            config.set_value("harmonyos_tools_dir", str(tools))
        with pytest.raises(config.ConfigError, match="running"):
            config.reset("harmonyos_tools_dir")
        assert config.set_value("language", "zh") == "zh"
    assert config.set_value("harmonyos_tools_dir", str(tools)) == str(tools)


@pytest.mark.symlinks
def test_reads_create_nothing_and_never_block(tmp_path, monkeypatch):
    cfg = tmp_path / "missing"
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(cfg))
    for key in config.SETTINGS:
        config.get(key)
    assert config.running_migration() is None and messages.language() in ("en", "zh")
    assert not cfg.exists()
    if os.name == "nt":  # the rest: a FIFO and a link, POSIX's
        return
    cfg.mkdir(mode=0o700)
    os.mkfifo(cfg / "config.json")  # with no writer, a blocking open would wait forever
    result = []
    reader = threading.Thread(target=lambda: result.append(pytest.raises(config.ConfigError, config.value, "x")),
                              daemon=True)
    reader.start()
    reader.join(10)
    assert result and "not a regular file" in str(result[0].value)
    os.unlink(cfg / "config.json")
    (cfg / "folder").mkdir()
    (cfg / "config.json").symlink_to(cfg / "folder")  # a folder, through a link: a clear error, never a traceback
    with pytest.raises(config.ConfigError, match="not a regular file"):
        config.set_value("language", "en")
    os.unlink(cfg / "config.json")
    (cfg / "config-tmp-x.json").mkdir()  # matches the stale-temp sweep: skipped, never a crash
    assert config.set_value("language", "en") == "en"


@pytest.mark.symlinks
def test_hvigor_chars(tmp_path, monkeypatch):  # a short name: tmp_path holds it, and the folder is at most 120 characters
    """A migrations path with a character hvigor refuses (outside [A-Za-z0-9 _.()@-]) is refused, as hvigor resolves."""
    def use(p: Path) -> str:
        if os.name == "nt":
            monkeypatch.setattr(config, "default_migrations_dir", lambda: p)
            return str(config.migrations_dir())
        return config.set_value("migrations_dir", f'"{p}"')

    for ok in ("a (b)@c", "d-e_f.g"):
        assert use(tmp_path / ok) == str(tmp_path / ok)
    (tmp_path / "下载").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "下载")
    (tmp_path / "file").write_text("")
    for bad, why in (("下载", "下"), ("a+b", r"\+"), ("link", "下"), ("file", "not a folder"))[:3 if os.name == "nt" else 4]:
        with pytest.raises(config.ConfigError, match=why):
            use(tmp_path / bad)
    if os.name == "nt":
        return
    write_config(migrations_dir=str(tmp_path / "link"))  # set by hand: the accessor refuses it too
    with pytest.raises(config.ConfigError, match="下"):
        config.migrations_dir()


def test_a_childs_home_is_the_tests_own(tmp_path):
    """A child a test starts (`python -I`, beyond conftest's replacements) has its home in the test's own folder."""
    from conftest import SYSTEM_DRIVE

    code = "from pathlib import Path; from harmonify import config; print(Path.home()); print(config.default_migrations_dir())"
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    home, migrations = r.stdout.splitlines()
    assert Path(home) == tmp_path / "home"
    assert Path(migrations).is_relative_to(SYSTEM_DRIVE if os.name == "nt" else tmp_path / "home")


@pytest.mark.windows
def test_a_childs_root_is_never_the_real_one():
    """A child a test starts runs harmonify without the test's own root: conftest's %SystemDrive% gives it a
    throwaway one, never this computer's %ProgramData%\\Harmonify (it would claim the real root, or be refused by it)."""
    from conftest import SYSTEM_DRIVE

    code = "from harmonify import config; print(config.windows_root())"
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert r.stdout.strip() == os.path.join(SYSTEM_DRIVE, "ProgramData", "Harmonify")


@pytest.mark.windows
def test_the_agents_tool_keeps_harmonifys_root(tmp_path):
    """The root follows the asking process's %SystemDrive%, which the agent can set in its shell: hmfy and
    harmonify-build take harmonify's own from the round's values file, so their lock files and tool folder never move."""
    from conftest import SYSTEM_DRIVE
    from harmonify.migration import agent_loop
    from harmonify.system import env

    code = "from harmonify.system import env; env.agent_tool(); from harmonify import config; print(config.windows_root())"
    (tmp_path / "ProgramData").mkdir()
    for kind in env.TOOLS:
        folder = tmp_path / kind / "work"
        folder.mkdir(parents=True)
        agent_loop.write_values(folder.parent, kind, {})
        moved = env.agent_env(dict(os.environ), folder.parent, kind) | {"SYSTEMDRIVE": str(tmp_path)}  # the agent's shell
        r = subprocess.run([sys.executable, "-I", "-c", code], env=moved, capture_output=True, text=True, check=True)
        assert r.stdout.strip() == os.path.join(SYSTEM_DRIVE, "ProgramData", "Harmonify"), kind


@pytest.mark.windows
@pytest.mark.path_room
def test_windows_everything_in_the_root(tmp_path, monkeypatch):
    """Windows: settings, tool, signing and temp folders live in %ProgramData%\\Harmonify, private, others' refused."""
    from harmonify import cli, signing
    from harmonify.ai.claude_code import ClaudeCode
    from harmonify.migration.layout import Migration
    from harmonify.system import env, files, win32

    monkeypatch.delenv("HARMONIFY_CONFIG_DIR")  # Windows' default, not the test's
    root, room = config.windows_root(), config.PATH_ROOM
    monkeypatch.setattr(config, "PATH_ROOM", 0)  # tmp_path's stand-in root is longer than a real one
    assert config.config_path() == root / "settings" and signing.signing_dir() == root / "signing"
    assert config.get("tools_dir")[0] == str(root / "tools")
    cli._temp_folder()
    config.config_dir()
    tmp = str(root / "tmp")
    assert env.TEMP == tempfile.gettempdir() == tmp and win32.is_private(root)
    assert [files.marked(root / f) for f in ("", "tmp", "settings")] == ["root", "temp", "settings"]
    child = subprocess.run([sys.executable, "-c", "import os; print(os.environ['TEMP'], os.environ['TMP'])"],
                           env=env.allowed(), capture_output=True, text=True, encoding="utf-8", check=True)
    assert child.stdout.split() == [tmp, tmp]
    m = Migration(tmp_path / "m")
    assert ClaudeCode().env(m)["TEMP"] == str(m.work / ".harmonify/tmp")

    monkeypatch.setattr(config, "PATH_ROOM", room)
    with pytest.raises(config.ConfigError) as e:  # past 89 characters, though conftest says long paths are on
        config._migrations_safe(Path("C:\\" + "m" * 87))
    assert e.value.key == "config.path_too_long"
    config._migrations_safe(Path("C:\\" + "m" * 86))
    with pytest.raises(config.ConfigError) as e:  # one place: the setting itself is refused
        config.set_value("migrations_dir", "C:\\" + "m" * 86)
    assert e.value.key == "config.one_place.windows"

    def denied(path):  # another account's private folder: its rights can't even be read
        raise PermissionError(13, "Access is denied", str(path), 5)

    monkeypatch.setattr(win32, "held_security", denied)  # root_problem's one-handle read
    monkeypatch.setattr(win32, "security", denied)
    monkeypatch.setattr(win32, "is_private", denied)
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(root / "Projects", own=True)
    assert e.value.key == "config.root_taken.windows" and not (root / "Projects").exists()


@pytest.mark.windows
def test_windows_root_junctions_and_planted_entries(tmp_path, monkeypatch):
    """%ProgramData%\\Harmonify, or a top folder in it, that is a junction is refused (its target's rights are what get checked,
    and its maker can repoint it); a root made here is private from its first moment."""
    import _winapi
    import shutil

    from harmonify import signing
    from harmonify.system import files, win32

    for var in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(var, str(tmp_path / "Jane Doe"))
    root, elsewhere = config.windows_root(), tmp_path / "elsewhere"
    elsewhere.mkdir()
    shutil.rmtree(root)  # another account's junction in place of a root harmonify hasn't made yet
    _winapi.CreateJunction(str(elsewhere), str(root))
    for p in (root, root / "Projects"):
        with pytest.raises(config.ConfigError) as e:
            config.private_dir(p, own=True)
        assert e.value.key == "config.root_taken.windows"
    with pytest.raises(config.ConfigError):
        signing.signing_dir()
    assert not any(elsewhere.iterdir())
    os.rmdir(root)

    config.private_dir(root, "root", own=True)
    assert win32.is_private(root) and files.marked(root) == "root"
    _winapi.CreateJunction(str(elsewhere), str(root / "tmp"))
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(root / "tmp" / "x", own=True)
    assert e.value.key == "config.root_taken.windows" and not any(elsewhere.iterdir())
    os.rmdir(root / "tmp")
    _winapi.CreateJunction(str(elsewhere), str(root / "signing"))
    with pytest.raises(config.ConfigError):
        signing.signing_dir()
    os.rmdir(root / "signing")
    shutil.rmtree(root)


@pytest.mark.windows
def test_windows_planted_tools_are_never_listed_or_run(tmp_path, monkeypatch):
    """Another account's %ProgramData%\\Harmonify holding a complete HarmonyOS tools import, or another account's tools or signing
    folder in this account's own %ProgramData%\\Harmonify: the finder never lists it, check never runs its node, and the tool
    folder and the signing folder are refused."""
    from harmonify import signing, toolchain
    from harmonify.toolchain import huawei, paths
    from harmonify.system import win32

    for var in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(var, str(tmp_path / "Jane Doe"))
    planted = config.windows_root() / "tools" / "harmonyos" / "6.1.1.280"
    config.private_dir(config.windows_root() / "tools", own=True)  # harmonify's own: private from creation
    for f in paths.required("harmonyos", "6.1.1.280", planted):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x", encoding="utf-8")
    (planted / toolchain.COMPLETE).write_text(json.dumps({"kind": "harmonyos", "version": "6.1.1.280"}),
                                              encoding="utf-8")
    assert planted in [tl.root for tl in huawei.find()]  # this account's own: listed
    real_sid = win32.user_sid
    monkeypatch.setattr(win32, "user_sid", lambda: "S-1-5-21-0-0-0-1001")  # now another account's
    checked = []
    monkeypatch.setattr(huawei, "check", lambda tl: checked.append(tl.root) or [])
    assert planted not in [tl.root for tl in huawei.find()]
    with contextlib.suppress(config.ConfigError):
        config.harmonyos_tools_dir()
    assert planted not in checked
    for read in (toolchain.tools_dir, signing.signing_dir):  # conftest replaces default_migrations_dir
        with pytest.raises(config.ConfigError) as e:
            read()
        assert e.value.key == "config.root_taken.windows"

    # this account's own root, made by hand, with a top folder another account put in it before it was made private
    monkeypatch.setattr(win32, "user_sid", real_sid)
    (config.windows_root() / "signing").mkdir()
    real_held = win32.held_security  # root_problem's one-handle read
    theirs = {config.windows_root() / "tools", config.windows_root() / "signing"}
    monkeypatch.setattr(win32, "held_security", lambda p: ("S-1-5-21-0-0-0-1001", *real_held(p)[1:])
                        if Path(p) in theirs else real_held(p))
    assert planted not in [tl.root for tl in huawei.find()] and planted not in checked
    for read in (toolchain.tools_dir, signing.signing_dir):
        with pytest.raises(config.ConfigError) as e:
            read()
        assert e.value.key == "config.root_taken.windows"
    with pytest.raises(config.ConfigError) as e:  # a writer as well, before anything is made in it
        config.private_dir(config.windows_root() / "tools" / "gradle-home", own=True)
    assert e.value.key == "config.root_taken.windows"
    # Administrators' with this account's private rights (made from an administrator window) is used as it is
    monkeypatch.setattr(win32, "held_security", lambda p: (win32.ADMINS, *real_held(p)[1:]))
    assert config.root_problem(config.windows_root()) is None and config.root_problem(config.windows_root() / "tools") is None


@pytest.mark.symlinks
def test_root_folders_are_used_as_found_or_refused_never_repaired(tmp_path, monkeypatch):
    """The Windows root and its top folders are used as found or refused, never repaired.

    Repaired rights would pass down and make what another account put inside look private."""
    import shutil
    import types

    import harmonify.system
    from harmonify import signing, toolchain
    from harmonify.system import files
    from harmonify.toolchain import java

    me, other, admins, users = "S-1-5-21-0-0-0-1000", "S-1-5-21-0-0-0-1001", "S-1-5-32-544", "S-1-5-11"
    root = tmp_path / "Harmonify"
    monkeypatch.setattr(config, "windows_root", lambda: root)
    monkeypatch.setattr(config, "PATH_ROOM", 0)  # tmp_path is longer than a real root
    owner: dict[str, str] = {}
    open_to_others: set[str] = set()
    repaired: list[object] = []

    def made(p):  # harmonify's own CreateDirectoryW with a private access list
        os.mkdir(p)
        owner[Path(p).name] = me

    def make_private_dir(p):
        if os.path.lexists(p):
            raise FileExistsError(p)
        made(p)

    def held_security(p):  # one look at the name itself, as one handle opened with OPEN_REPARSE_POINT: a link is
        # seen, never followed; the rights read are that name's
        if stat.S_ISLNK(os.lstat(p).st_mode):
            return None
        return owner.get(Path(p).name, me), True, [(0, me)] + [(0, users)] * (Path(p).name in open_to_others)

    def in_root(paths):  # the settings folder (HARMONIFY_CONFIG_DIR, outside the root) is Windows' own business
        return [q for q in paths if Path(q) == root or root in Path(q).parents]

    def followed(p):  # GetNamedSecurityInfoW: follows a junction to its target's rights; fine outside the root
        if Path(p) == root or root in Path(p).parents:
            raise AssertionError(f"{p}: the root's rights must come from the handle that saw it wasn't a link")
        return me, True, [(0, me)]

    fake = types.SimpleNamespace(ADMINS=admins, SYSTEM="S-1-5-18", DENIED_ACE=1, user_sid=lambda: me,
                                 held_security=held_security, security=followed,
                                 make_private_dir=make_private_dir, make_private=repaired.append,
                                 is_private=lambda p: True,  # Windows: the settings folder's own check
                                 opens_to_others=lambda aces: any(s not in (me, admins, "S-1-5-18") for k, s in aces
                                                                  if k != 1),
                                 ui_language=lambda: 0x0409, locale_name=lambda lcid: "en-US",  # its display language
                                 keep_box_entries=lambda old, new: None)  # files.replace: no sandbox here
    monkeypatch.setitem(sys.modules, "harmonify.system.win32", fake)
    monkeypatch.setattr(harmonify.system, "win32", fake, raising=False)

    config.private_dir(root / "signing", own=True)  # made here: private, marked
    assert signing.signing_dir() == root / "signing" and files.marked(root / "signing") == "signing"
    for key in ("migrations_dir", "tools_dir"):  # one place: never set elsewhere, a saved one ignored
        with pytest.raises(config.ConfigError) as e:
            config.set_value(key, str(tmp_path / "elsewhere"))
        assert e.value.key == "config.one_place.windows"
    write_config(tools_dir=str(tmp_path / "elsewhere"))
    assert toolchain.tools_path() == root / "tools"
    (root / "tools").mkdir()  # by hand: ProgramData's inherited rights
    open_to_others.add("tools")
    for make in (toolchain.tools_dir, lambda: config.private_dir(root, "root", own=True)):
        with pytest.raises(config.ConfigError) as e:
            make()
        assert e.value.key == "config.root_open.windows"
    assert not in_root(repaired) and "tools" in open_to_others
    owner["tools"] = admins  # an administrator's: used only with this account's private rights already
    with pytest.raises(config.ConfigError):
        toolchain.tools_dir()
    open_to_others.discard("tools")
    assert toolchain.tools_dir() == root / "tools"
    os.rename(root / "tools", tmp_path / "mine")  # the name switched to a link to this account's own folder
    os.symlink(tmp_path / "mine", root / "tools")
    with pytest.raises(config.ConfigError) as e:
        toolchain.tools_dir()
    assert e.value.key == "config.root_taken.windows"
    os.unlink(root / "tools")
    os.rename(tmp_path / "mine", root / "tools")
    (root / "Projects").mkdir()
    open_to_others.add("Projects")  # it holds the migrations: the rights fix, never "remove it" first
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(root / "Projects" / "app_1", own=True)
    assert e.value.key == "config.root_open_projects.windows"

    open_to_others.add("Harmonify")  # the root itself open to others: refused, not repaired
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(root / "tmp", own=True)
    assert e.value.key == "config.root_open.windows" and not in_root(repaired) and not (root / "tmp").exists()

    shutil.rmtree(root)  # removed, then made again by another account: a setting saved there is refused
    owner.clear()
    open_to_others.clear()
    (root / "tools" / "java" / "21").mkdir(parents=True)
    owner["Harmonify"] = other
    write_config(java_home=str(root / "tools" / "java" / "21"))
    with pytest.raises(config.ConfigError) as e:
        java.find()
    assert e.value.key == "config.root_taken.windows"

    shutil.rmtree(root)  # tmp appears (another account's) between the check and the making: checked as found
    owner.clear()

    def raced(p):
        if Path(p).name == "tmp":
            os.mkdir(p)
            owner["tmp"] = other
        make_private_dir(p)

    fake.make_private_dir = raced
    with pytest.raises(config.ConfigError) as e:
        config.private_dir(root / "tmp", own=True)
    assert e.value.key == "config.root_taken.windows"

    # the root missing: no path under it is ever passed, as another account could move its own in before the use,
    # and a reader never makes it (a missing one stays missing) ...
    shutil.rmtree(root)
    owner.clear()
    fake.make_private_dir = make_private_dir
    with pytest.raises(config.ConfigError) as e:
        toolchain.tools_dir()
    assert e.value.key == "config.root_missing.windows" and not os.path.lexists(root)
    messages.language.cache_clear()
    messages.language()  # every text's first read
    assert not os.path.lexists(root)
    # ... a writer makes it (this account's, private, marked) and refuses one another account moves in at that
    # moment, or moves out again
    assert config.private_dir(root / "tools", own=True) == root / "tools" and files.marked(root) == "root"
    assert owner["Harmonify"] == me and toolchain.tools_dir() == root / "tools"
    shutil.rmtree(root)

    def moved_in(p):
        os.mkdir(p)
        owner["Harmonify"] = other
        raise FileExistsError(p)

    def moved_out(p):
        raise FileExistsError(p)

    for move in (moved_in, moved_out):
        fake.make_private_dir = move
        with pytest.raises(config.ConfigError) as e:
            config.private_dir(root / "tools", own=True)
        assert e.value.key == "config.root_taken.windows"
        shutil.rmtree(root, ignore_errors=True)
    fake.make_private_dir = make_private_dir
    config.private_dir(root / "tools", own=True)  # made again, this account's; then gone between the reader's two looks at it
    real_lexists = os.path.lexists

    def gone_after(q):
        there = real_lexists(q)
        if there and Path(q) == root:
            shutil.rmtree(root)
        return there

    monkeypatch.setattr(os.path, "lexists", gone_after)
    with pytest.raises(config.ConfigError) as e:
        toolchain.tools_dir()
    assert e.value.key == "config.root_taken.windows"
    monkeypatch.setattr(os.path, "lexists", real_lexists)

    # a ProgramData moved to a path builds can't use: refused by name, never a quiet fallback to the refused home
    monkeypatch.setattr(config, "windows_root", lambda: tmp_path / "Program Data" / "Harmonify")
    with pytest.raises(config.ConfigError) as e:
        toolchain.tools_dir()
    assert e.value.key == "config.root_unsafe.windows"


def test_windows_tool_paths_java_can_read(tmp_path, monkeypatch):
    """Windows: a tool folder Java can't read (ANSI code page) is refused when set, before a signing fails on it."""
    monkeypatch.setattr(sys, "platform", "win32")
    for bad in ("工具", "a+b"):  # the rule itself: on real Windows the setting is refused anyway
        with pytest.raises(config.ConfigError) as e:
            config.tools_dir_safe(tmp_path / bad)
        assert e.value.key == "config.tools_dir_chars"
    assert config.tools_dir_safe(tmp_path / "tools-1_x.y@z") == tmp_path / "tools-1_x.y@z"
    for name in ("华为 tools", "DevEco Studio"):
        (tmp_path / name / "sdk/default").mkdir(parents=True)
    with pytest.raises(config.ConfigError) as e:
        config.set_value("harmonyos_tools_dir", str(tmp_path / "华为 tools"))
    assert e.value.key == "config.harmonyos_tools_chars"
    assert config.set_value("harmonyos_tools_dir", str(tmp_path / "DevEco Studio")) == str(tmp_path / "DevEco Studio")


def test_windows_found_tools_java_cant_read_are_skipped(tmp_path, monkeypatch):
    """A found HarmonyOS tools folder Java can't read on Windows (a non-ASCII home's, newer) is passed over for a
    usable one, never picked and then refused on every read; with nothing else, setup offers the zip (check fails)."""
    from harmonify.toolchain import huawei

    monkeypatch.setattr(sys, "platform", "win32")
    newer, older = (huawei.Tools(tmp_path / name, "clt", v)
                    for name, v in (("张三", "6.1.2.100"), ("tools", "6.1.1.280")))
    real = huawei.check
    monkeypatch.setattr(huawei, "check", lambda tl: [] if tl is older else real(tl))  # only the older one builds
    monkeypatch.setattr(huawei, "find", lambda: [newer, older])
    assert real(newer)[0].key == "config.harmonyos_tools_chars"
    assert config.harmonyos_tools_dir() == older.root


@pytest.mark.parametrize("name", ["migration_phones", "test_phones"])
def test_a_phone_list_that_isnt_an_object_names_the_setting(name):
    """config.json is one JSON object but its phone list isn't: the text names that setting, not the whole file."""
    (config.config_dir() / "config.json").write_text(json.dumps({name: ["HMX"]}))
    with pytest.raises(SystemExit) as e:
        config.phones()
    assert e.value.key == "config.value_not_object" and e.value.params["key"] == name
