import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harmonify.config import ConfigError
from harmonify.devices import servers
from harmonify.devices.servers import Free, Ours, Unknown
from harmonify.system import processes

START_SERVERS = servers.start_servers  # the real one: conftest stubs it for every test
SERVE = "import socket,time;s=socket.socket();s.bind(('127.0.0.1',0));s.listen();print(s.getsockname()[1],flush=True);time.sleep(60)"


def serve(exe):
    """A server on an OS-picked port, run by `exe` (a copy of this Python): (port, child). Never 5037/8710."""
    child = subprocess.Popen([exe, "-c", SERVE], stdout=subprocess.PIPE, text=True,
                             env={**os.environ, "PYTHONHOME": sys.base_prefix})
    assert child.stdout
    timer = threading.Timer(30, child.kill)  # a pipe can't be select()ed on Windows
    timer.start()
    line = child.stdout.readline()
    timer.cancel()
    if not line:
        pytest.fail("the test server didn't start")
    return int(line), child


@pytest.fixture(scope="module")
def adb_copy(tmp_path_factory):
    """One copy of this Python named `adb` per module (/tmp is a small RAM disk here). Windows: `adb.exe`, the base
    interpreter (a venv's python.exe only launches it) with its DLLs beside it."""
    folder = tmp_path_factory.mktemp("bin")
    if os.name != "nt":
        exe = folder / "adb"
        shutil.copy2(Path(sys.executable).resolve(), exe)
        return exe
    base = Path(sys._base_executable).resolve()
    for dll in base.parent.glob("*.dll"):
        shutil.copy2(dll, folder)
    shutil.copy2(base, folder / "adb.exe")
    return (folder / "adb.exe").resolve()


@pytest.fixture
def real_lookup(monkeypatch):
    """The real listener lookup, which conftest's isolate hides: for a test that gives its own server."""
    monkeypatch.setattr(servers, "listening", processes.listening)


@pytest.fixture
def listener(adb_copy, real_lookup):
    port, child = serve(adb_copy)
    try:
        yield port, adb_copy
    finally:
        child.kill()
        child.wait()


def fake_listener(monkeypatch, pid):
    monkeypatch.setattr(servers, "listening", lambda ports: [(4242, pid)] if 4242 in ports else [])


def test_free_port(real_lookup):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert servers.server_program(port, "adb") == Free()


def test_own_listener_is_ours(listener):
    port, exe = listener
    assert servers.server_program(port, "adb") == Ours(exe)
    assert servers.program("adb", None, port) == exe


def test_wrong_name_unknown(listener):
    assert isinstance(servers.server_program(listener[0], "hdc"), Unknown)


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_deleted_program_unknown(tmp_path, real_lookup):
    exe = tmp_path / "adb"
    shutil.copy2(Path(sys.executable).resolve(), exe)
    port, child = serve(exe)
    try:
        exe.unlink()  # the running server's program file is gone: /proc/<pid>/exe ends in " (deleted)"
        found = servers.server_program(port, "adb")
        assert isinstance(found, Unknown) and found.why.startswith("a removed or replaced program")
    finally:
        child.kill()
        child.wait()


def test_other_user_unknown(monkeypatch):
    fake_listener(monkeypatch, None)  # psutil hides another user's pid
    assert servers.server_program(4242, "adb") == Unknown("run by another user or not visible")
    fake_listener(monkeypatch, os.getpid())
    monkeypatch.setattr(servers, "mine", lambda p: False)
    assert servers.server_program(4242, "adb") == Unknown("run by another user")

    def hidden(p):  # Windows: an elevated server's owner can't be read
        raise servers.psutil.AccessDenied(p.pid)

    monkeypatch.setattr(servers, "mine", hidden)
    assert servers.server_program(4242, "adb") == Unknown("run by another user or not visible")


def test_no_test_finds_a_server_already_running(adb_copy, monkeypatch):
    """A test never finds this computer's running adb or hdc server: none running, no program, on every computer."""
    from harmonify.agent.hmfy import settings

    port, child = serve(adb_copy)
    try:
        monkeypatch.setenv(servers.ADB_PORT_ENV, str(port))
        with pytest.raises(ConfigError, match="adb not found"):
            settings.adb_path(start=False)
    finally:
        child.kill()
        child.wait()


def test_program_unknown_stops(monkeypatch, tmp_path):
    monkeypatch.setattr(servers, "server_program", lambda port, name: Unknown("run by another user"))
    with pytest.raises(ConfigError, match="4242"):
        servers.program("adb", tmp_path / "adb", 4242)
    monkeypatch.setattr(servers, "server_program", lambda port, name: Free())
    with pytest.raises(ConfigError):
        servers.program("adb", tmp_path / "adb", 4242)  # free port, no program of our own


@pytest.mark.symlinks
@pytest.mark.posix  # Linux's HOME rule and a link; the Windows half runs here with the platform faked
def test_own_adb_keeps_its_key_in_the_tool_folder(tmp_path, monkeypatch):
    """harmonify's own adb runs with HOME in the tool folder on Linux, also through a link; the user's adb gets nothing."""
    import json

    from harmonify import config
    from harmonify.agent.hmfy import settings
    from harmonify.devices import emulator
    from harmonify.toolchain import android_sdk

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        monkeypatch.delenv(var, raising=False)
    assert settings.adb_missing()
    tools = android_sdk.own_sdk() / "platform-tools"
    tools.mkdir(parents=True)
    for name in ("adb", "source.properties"):
        (tools / name).write_text("x", encoding="utf-8")
    (tools / ".complete").write_text(json.dumps({"kind": "android-sdk", "version": "platform-tools"}), encoding="utf-8")
    own = settings.adb_path()
    home = {"HOME": str(android_sdk.android_home())}
    assert own == tools / "adb" and not settings.adb_missing() and servers.adb_env(own) == home
    assert (android_sdk.android_home() / ".android").is_dir()  # made first: adb aborts when it can't create it
    link = tmp_path / "tools-link"  # the same adb through a link (a tool folder setting pointing at one)
    link.symlink_to(android_sdk.own_sdk().parent)
    assert servers.adb_env(link / "android-sdk/platform-tools/adb") == home
    calls = []
    monkeypatch.setattr(emulator, "sh", lambda argv, **k: calls.append(k["env"]) or subprocess.CompletedProcess(
        argv, 0, "", ""))
    user = tmp_path / "sdk/platform-tools/adb"
    user.parent.mkdir(parents=True)
    user.write_text("x", encoding="utf-8")
    config.update(lambda data: data.update(android_sdk_dir=str(tmp_path / "sdk")))
    assert settings.adb_path() == user and servers.adb_env(user) == {}
    emulator._adb("devices")
    emulator._adb("-s", "emulator-5580", "emu", "avd", "name")
    assert calls[0].get("HOME") == calls[1].get("HOME") == os.environ["HOME"]  # the serving adb's (test_emulator)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(emulator, "adb_path", lambda: own)  # adb.exe there
    calls.clear()
    emulator._adb("-s", "emulator-5580", "emu", "avd", "name")
    assert servers.adb_env(own) == {} and calls[0].get("HOME") != home["HOME"]  # Windows: the profile


def test_an_adb_server_that_died_is_started_the_shared_way_first(monkeypatch, tmp_path):
    """A dead adb server is started the shared way first, so no adb command starts it inside its own unit or job."""
    from harmonify.agent.hmfy import settings

    adb, started = tmp_path / "adb", []
    adb.touch()
    running: list[Free | Ours] = [Free()]
    monkeypatch.setattr(servers, "server_program", lambda port, name: running[0])
    monkeypatch.setattr(settings, "_adb_found", lambda: adb)

    def start(log, *names):
        started.append((names, settings.adb_path(start=False)))
        running[0] = Ours(adb)

    monkeypatch.setattr(servers, "start_servers", start)
    assert settings.adb_path() == adb and started == [(("adb",), adb)]
    assert settings.adb_path() == adb and len(started) == 1  # running: nothing started


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS: no other user's sockets without root")
def test_macos_listeners_without_root(monkeypatch, real_lookup):
    """On macOS a listener is found through this user's processes, another user's by connection; bound isn't listening."""
    import psutil


    with socket.socket() as s, socket.socket() as bound:
        s.bind(("127.0.0.1", 0))
        s.listen()
        bound.bind(("127.0.0.1", 0))
        port, idle = s.getsockname()[1], bound.getsockname()[1]
        assert processes.listening({port, idle}) == [(port, os.getpid())]
        monkeypatch.setattr(psutil, "process_iter", lambda: iter(()))  # as if another user's
        assert processes.listening({port, idle}) == [(port, None)]
        assert servers.server_program(port, "adb") == Unknown("run by another user or not visible")


@pytest.mark.posix  # faked darwin: os.getuid
def test_macos_listener_that_starts_during_the_scan_is_ours(monkeypatch):
    """On macOS a server that starts listening during the scan is still ours; without IPv6 only IPv4 is tried."""
    import psutil


    real = socket.socket
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(socket, "socket", lambda family=socket.AF_INET, *a: real(family, *a) if family != socket.AF_INET6
                        else (_ for _ in ()).throw(OSError("Address family not supported by protocol")))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        assert processes.listening({port}) == []  # bound, not listening
        s.listen()
        scans = iter([[], [psutil.Process()]])  # the first scan ran before listen()
        monkeypatch.setattr(psutil, "process_iter", lambda: iter(next(scans)))
        assert processes.listening({port}) == [(port, os.getpid())]


@pytest.mark.posix  # faked darwin: os.getuid
def test_macos_listener_found_past_a_process_that_cant_be_read(monkeypatch):
    """On macOS a process whose sockets can't be read is skipped, and the listener is still found."""
    import types

    import psutil


    def unreadable(kind):
        raise RuntimeError("proc_pidinfo(PROC_PIDLISTFDS) 2/2 syscall failed")
    hub = types.SimpleNamespace(pid=1, uids=lambda: types.SimpleNamespace(real=os.getuid()), net_connections=unreadable)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([hub, psutil.Process()]))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert processes.listening({port}) == [(port, os.getpid())]


def test_a_hdc_macos_marks_as_downloaded_is_never_started(monkeypatch, tmp_path):
    """An hdc macOS marked as downloaded is never started (its first run waits on a macOS question); the log says why."""
    from harmonify.agent.hmfy import settings
    from harmonify.system import host

    hdc, ran, log = tmp_path / "hdc", [], []
    monkeypatch.setattr(servers, "server_program", lambda port, name: Free())
    monkeypatch.setattr(settings, "hdc_cmd", lambda: [str(hdc)])
    monkeypatch.setattr(servers.subprocess, "run", lambda argv, **k: ran.append(argv))
    monkeypatch.setattr(host, "quarantined", lambda p: p == hdc)
    START_SERVERS(log.append, "hdc")
    assert ran == [] and log == [f"couldn't start the hdc server: macOS marks {hdc} as downloaded from the Internet"]
    monkeypatch.setattr(host, "quarantined", lambda p: False)
    START_SERVERS(log.append, "hdc")
    assert ran == [[str(hdc), "start"]] and len(log) == 1
