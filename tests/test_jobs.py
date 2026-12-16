import _thread
import subprocess
import sys
import threading
import time

import psutil
import pytest

from harmonify import system

pytestmark = pytest.mark.windows

PING = ["ping", "-t", "127.0.0.1"]
BASE_PY = getattr(sys, "_base_executable", sys.executable)  # no venv launcher between us and the child
# grandchildren started every way a program might try to outlive its parent
SPAWN = r"""
import subprocess, time
ping = ["ping", "-t", "127.0.0.1"]
subprocess.Popen(ping, stdout=subprocess.DEVNULL)
subprocess.Popen(ping, stdout=subprocess.DEVNULL, creationflags=subprocess.DETACHED_PROCESS)
subprocess.Popen("cmd /c start /b ping -t 127.0.0.1 > nul")
try:
    subprocess.Popen(ping, stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)
except OSError:
    subprocess.Popen(ping, stdout=subprocess.DEVNULL)  # refused: the count stays four
print("up", flush=True)
time.sleep(300)
"""
HOLDER = r"""
import os, subprocess, sys, time
from pathlib import Path
from harmonify.system.jobs import Run
r = Run(Path(sys.argv[1]))
r.open()
for name in ("session1", "install"):
    r.start(name, ["ping", "-t", "127.0.0.1"], stdout=subprocess.DEVNULL)
r.start("emulator", ["ping", "-t", "127.0.0.1"], tag="5580", stdout=subprocess.DEVNULL)
print(os.getpid(), *(p.pid for p in r._procs.values()), flush=True)
time.sleep(300)
"""


def _pings(since: float) -> list[psutil.Process]:
    return [p for p in psutil.process_iter(["name", "create_time"])
            if (p.info["name"] or "").lower() == "ping.exe" and p.info["create_time"] >= since - 1]


def _gone(procs: list[psutil.Process], within: float) -> bool:
    end = time.monotonic() + within
    while any(_not_exited(p) for p in procs):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def test_stop_ends_every_grandchild(tmp_path):
    from harmonify.system.processes import Run

    since, run = time.time(), Run(tmp_path)
    run.open()
    p = run.start("session1", [BASE_PY, "-c", SPAWN], stdout=subprocess.PIPE)
    assert p.stdout.readline().strip() == b"up"
    end = time.monotonic() + 10
    while len(pings := _pings(since)) < 4 and time.monotonic() < end:
        time.sleep(0.1)
    assert len(pings) == 4
    run.stop("session1", 10)
    assert _gone(pings, 2) and p.poll() is not None
    run.close()


def _not_exited(q):
    """Whether `q` still runs, asked of Windows itself. Not psutil: it counts a pid Windows still lists as alive, and
    an exited process stays listed while another process (its own parent, ending too) holds a handle to it."""
    import ctypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x00100000, False, q.pid)  # SYNCHRONIZE
    if not h:
        return False
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(h), 0) != 0  # 0: signalled, it exited
    finally:
        k.CloseHandle(ctypes.c_void_p(h))


@pytest.mark.parametrize("openable", [True, False])
def test_the_emulator_port_is_announced_until_its_processes_are_gone(tmp_path, monkeypatch, openable):
    """The emulator's port stays announced until every process of its job has exited, even one harmonify can't open."""
    from harmonify.system import jobs

    if not openable:
        monkeypatch.setattr(jobs.win32, "process_handle", lambda pid: None)

    since, run = time.time(), jobs.Run(tmp_path)
    p = run.start("emulator", [BASE_PY, "-c", SPAWN], tag="5582", stdout=subprocess.PIPE)
    assert p.stdout.readline().strip() == b"up"
    end = time.monotonic() + 10
    while len(pings := _pings(since)) < 4 and time.monotonic() < end:
        time.sleep(0.1)
    mutex, at_close, close = run._mutexes["emulator"], [], jobs.win32.close
    monkeypatch.setattr(jobs.win32, "close", lambda h: (h == mutex and at_close.append(
        (p.poll(), [q for q in pings if _not_exited(q)])), close(h))[1])
    run.stop("emulator", 0)
    assert len(pings) == 4 and at_close and at_close[0][0] is not None and at_close[0][1] == []


def test_forwarded_commands_each_get_a_job_the_run_ends(tmp_path):
    """The mailbox starts device commands at once, all named `forward`: none replaces another, and close ends them."""
    from harmonify.system.processes import Run

    since, run = time.time(), Run(tmp_path)
    run.open()
    procs = [run.start("forward", PING, stdout=subprocess.DEVNULL) for _ in range(2)]
    assert all(p.poll() is None for p in procs)
    run.close()
    assert _gone(_pings(since), 2) and all(p.poll() is not None for p in procs)


def test_a_killed_harmonify_leaves_nothing(tmp_path):
    from harmonify.system import processes

    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path)], stdout=subprocess.PIPE)
    try:
        holder_pid, *pids = map(int, holder.stdout.readline().split())
        assert processes.emulator_ports(True) == [5580]  # the emulator's port, announced while it runs
        children = [psutil.Process(pid) for pid in pids]
        psutil.Process(holder_pid).kill()  # TerminateProcess: no clean-up code runs
        assert _gone(children, 2)
        assert processes.emulator_ports(True) == []
    finally:
        holder.kill()
        holder.wait(10)


def test_a_failed_placement_leaves_no_suspended_child(tmp_path, monkeypatch):
    from harmonify.system import jobs

    before = {p.pid for p in psutil.Process().children()}

    def refuse(job, process):
        raise OSError(5, "refused")

    monkeypatch.setattr(jobs.win32, "assign", refuse)
    with pytest.raises(OSError, match="refused"):
        jobs.Run(tmp_path).start("session1", PING, stdout=subprocess.DEVNULL)
    assert not [p for p in psutil.Process().children() if p.pid not in before and _not_exited(p)]


@pytest.mark.parametrize("what", ["popen", "sleep"])
def test_long_waits_wake_for_ctrl_c(what):
    p = subprocess.Popen(PING, stdout=subprocess.DEVNULL) if what == "popen" else None
    threading.Timer(0.2, _thread.interrupt_main).start()
    start = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            system.wait(p, 30) if p else system.wait(30)
    finally:
        if p:
            p.kill()
            p.wait()
    assert time.monotonic() - start < 0.7


def test_sliced_waits_answer_as_one_wait():
    """An exit code 0 is an answer, an unset event's False isn't until the timeout, a timeout raises as Popen's."""
    assert system.wait(subprocess.Popen(["cmd", "/c", "exit 0"]), 10) == 0
    assert system.wait(threading.Event(), 0.3) is False
    p = subprocess.Popen(PING, stdout=subprocess.DEVNULL)
    try:
        start = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired) as e:
            system.wait(p, 0.6)
        assert e.value.timeout == 0.6 and 0.55 < time.monotonic() - start < 1.2
    finally:
        p.kill()
        p.wait()


BUILDER = r"""
import os, sys
from harmonify.agent.hmfy.settings import sh
print(os.getpid(), flush=True)
sh([sys.argv[1]], timeout=120, hold=0)
"""


def test_a_killed_hmfy_leaves_no_build(tmp_path):
    """A build stand-in (.bat, as hvigorw.bat) whose hmfy is killed outright: its job ends it and its children."""
    bat = tmp_path / "hvigorw.bat"
    bat.write_text("@ping -t 127.0.0.1 > nul\r\n", encoding="utf-8")
    since = time.time()
    hmfy = subprocess.Popen([sys.executable, "-c", BUILDER, str(bat)], stdout=subprocess.PIPE)
    try:
        hmfy_pid = int(hmfy.stdout.readline())
        end = time.monotonic() + 10
        while not (pings := _pings(since)) and time.monotonic() < end:
            time.sleep(0.1)
        build = [p for p in psutil.Process(hmfy_pid).children(recursive=True)] + pings
        assert pings and any(p.name().lower() == "cmd.exe" for p in build)
        psutil.Process(hmfy_pid).kill()
        assert _gone(build, 2)
    finally:
        hmfy.kill()
        hmfy.wait(10)


def test_a_blocked_start_names_smart_app_control(tmp_path, monkeypatch):
    from harmonify.agent.hmfy import settings
    from harmonify.messages import t
    from harmonify.system import host, jobs

    program = str(tmp_path / "hvigorw.bat")
    text = t("sac.blocked", path=program)

    def refused(*args, **kwargs):
        raise OSError(None, "blocked", None, 4551)  # ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION

    monkeypatch.setattr(host, "sac_state", lambda: "off")
    monkeypatch.setattr(subprocess, "Popen", refused)
    for start in (lambda: jobs.run([program], 10), lambda: settings.sh([program]),
                  lambda: jobs.Run(tmp_path).start("session1", [program])):
        with pytest.raises(OSError) as e:
            start()
        assert str(e.value) == text
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied")))
    with pytest.raises(PermissionError):
        settings.sh([program], hold=0)  # SAC off: the error stands
    monkeypatch.setattr(host, "sac_state", lambda: "on")  # on, and Windows didn't say why: SAC is named
    with pytest.raises(OSError) as e:
        settings.sh([program], hold=0)
    assert str(e.value) == text


def test_a_shared_server_leaves_harmonifys_job_where_it_may(monkeypatch):
    """A job refusing breakaway keeps the server inside it, and the server still starts."""
    from harmonify.devices import servers

    tried = []

    def run(argv, **kw):
        tried.append(kw["creationflags"] & subprocess.CREATE_BREAKAWAY_FROM_JOB)
        if len(tried) == 1:
            raise PermissionError(5, "Access is denied")  # breakaway refused
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    servers._start_windows(["adb", "start-server"], {})
    assert tried == [subprocess.CREATE_BREAKAWAY_FROM_JOB, 0]
