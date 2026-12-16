import contextlib
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

if os.name == "nt":  # before the import: macrun uses fcntl, which Windows lacks
    pytest.skip("POSIX process control", allow_module_level=True)

from harmonify.system import macrun  # noqa: E402

macos = pytest.mark.skipif(sys.platform != "darwin", reason="macOS's process control")


def _pids(path):
    """The pids a unit's script wrote, once all are there."""
    for _ in range(100):
        if path.exists() and len(lines := path.read_text().split()) >= 2:
            return [int(x) for x in lines]
        time.sleep(0.05)
    raise AssertionError(path.read_text() if path.exists() else "no pids written")


def _alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:  # reaped between the look and the status: gone
        return False


def _gone(pids, wait=5.0):
    end = time.monotonic() + wait
    while time.monotonic() < end:
        alive = [p for p in pids if _alive(p)]
        if not alive:
            return True
        time.sleep(0.05)
    return False


# a unit's command: a child in its group, and a daemon (a double fork: its parent exits at once, it goes to launchd in
# a new session before any poll sees it, so only its marker finds it)
# (python, not /bin/sleep: macOS hides its own programs' environments, and the marker is read from there)
PY = sys.executable
SPAWN = ("{py} -c 'import time; time.sleep(60)' & echo $! > {out}; "
         "{py} -c 'import os,sys,time; os.fork() and os._exit(0); os.setsid(); "
         "open(sys.argv[1],\"a\").write(\"%d\\n\" % os.getpid()); time.sleep(60)' {out}; wait")


@macos
def test_a_stop_ends_the_group_and_what_left_it(tmp_path):
    """stop ends the unit's group, every remembered process, and the daemon it left, found by the unit's marker."""
    run = macrun.Run(tmp_path)
    run.open()
    try:
        out = tmp_path / "pids"
        run.start("session1", ["/bin/sh", "-c", SPAWN.format(py=PY, out=out)])
        pids = _pids(out)
        run.stop("session1", 1)
        assert _gone(pids)
    finally:
        run.close()
    assert _gone(pids) and not list(macrun.runs_dir().iterdir())


@macos
@pytest.mark.parametrize("both", [False, True])
def test_a_run_killed_outright_leaves_nothing(tmp_path, both):
    """After kill -9 of harmonify its watcher ends the run; of both, the next start's sweep does; live runs stay."""
    script = ("import sys, time\nfrom pathlib import Path\nfrom harmonify.system import macrun\n"
              "r = macrun.Run(Path(sys.argv[1])); r.open()\n"
              f"r.start('session1', ['/bin/sh', '-c', {SPAWN.format(py=PY, out='$OUT')!r}])\n"
              "print(r._watcher.pid, flush=True); time.sleep(60)\n")
    out = tmp_path / "pids"
    child = subprocess.Popen([sys.executable, "-c", script, str(tmp_path)], stdout=subprocess.PIPE, text=True,
                             env=os.environ | {"OUT": str(out)})
    watcher = int(child.stdout.readline())
    pids = _pids(out)
    time.sleep(macrun.POLL * 1.5)
    live = macrun.Run(tmp_path)
    live.open()  # its sweep leaves the other, live run alone
    live.close()
    assert all(psutil.pid_exists(p) for p in pids)
    if both:
        os.kill(watcher, signal.SIGKILL)
    child.kill()
    child.wait()
    if both:
        assert not _gone(pids, 1)  # nothing ended them yet
        macrun.sweep()
    assert _gone(pids)


@macos
def test_the_emulators_console_port_is_held_while_it_runs(tmp_path):
    run = macrun.Run(tmp_path)
    run.open()
    try:
        run.start("emulator", ["/bin/sleep", "60"], tag="5580")
        assert 5580 in macrun.emulator_ports()
        run.stop("emulator", 0)
        assert 5580 not in macrun.emulator_ports()
    finally:
        run.close()


@macos
def test_an_emulator_that_ended_on_its_own_frees_its_port(tmp_path):
    """An emulator that exits by itself frees its port once the run sees it ended."""
    run = macrun.Run(tmp_path)
    run.open()
    try:
        run.start("emulator", [PY, "-c", "pass"], tag="5582").wait()
        assert not run.running("emulator")
        assert 5582 not in macrun.emulator_ports()
    finally:
        run.close()


@macos
def test_codex_commands_carry_the_runs_marker(monkeypatch):
    """Codex's commands carry the run's marker in their environment table, so they end with the unit."""
    from harmonify.ai import codex

    limits = codex.Limits([], [], {"session": {"PATH": "/usr/bin"}})
    assert macrun.MARKER not in " ".join(limits.set_args("session", "session3"))
    monkeypatch.setattr(macrun, "_current", "0123456789abcdef")
    assert f'{macrun.MARKER} = "0123456789abcdef:session3"' in " ".join(limits.set_args("session", "session3"))
    assert f'{macrun.MARKER} = "0123456789abcdef"' in " ".join(limits.set_args("session"))  # doctor's read: no unit


def test_a_finished_units_group_is_never_signalled(tmp_path, monkeypatch):
    """stop, a new forward and close signal only groups still the run's, never a finished unit's reused pid."""
    sent, killpg = [], os.killpg
    monkeypatch.setattr(macrun.psutil, "pid_exists", lambda pid: True)  # every finished leader's pid in use again
    run = macrun.Run(tmp_path)
    run.open()
    try:
        done = run.start("session1", [PY, "-c", "pass"])
        forward = run.start("forward", [PY, "-c", "pass"])
        live = run.start("session2", [PY, "-c", "import time; time.sleep(60)"])
        done.wait()
        forward.wait()
        monkeypatch.setattr(macrun.os, "killpg", lambda pgid, sig: sent.append(pgid) or (
            pgid == live.pid and killpg(pgid, sig)))  # never a real signal to a finished unit's pid
        run.stop("session1", 0)
        run.start("forward", [PY, "-c", "pass"])  # the finished forward1 goes
    finally:
        run.close()
    assert done.pid not in sent and forward.pid not in sent
    assert live.pid in sent and live.poll() is not None


@pytest.mark.parametrize("remembered", [False, True])
def test_a_finished_units_group_taken_over_is_never_signalled(tmp_path, monkeypatch, remembered):
    """A finished unit's group id taken over by another process is never signalled, unless a remembered member is in it."""
    member = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"],
                              env={k: v for k, v in os.environ.items() if k != macrun.MARKER})
    run = macrun.Run(tmp_path)
    run._listing = tmp_path / "run.json"  # no watcher thread
    try:
        done = run.start("session1", [PY, "-c", "pass"])
        done.wait()
        if remembered:
            run._seen["session1"].add((member.pid, psutil.Process(member.pid).create_time()))
        sent, exists, getpgid = [], psutil.pid_exists, os.getpgid
        monkeypatch.setattr(macrun.psutil, "pid_exists", lambda pid: pid != done.pid and exists(pid))
        monkeypatch.setattr(macrun.os, "getpgid", lambda pid: done.pid if pid == member.pid else getpgid(pid))
        monkeypatch.setattr(macrun.os, "killpg", lambda pgid, sig: sent.append(pgid))
        run.stop("session1", 0)
        assert (done.pid in sent) == remembered
    finally:
        member.kill()
        member.wait()


def test_a_group_member_no_poll_saw_ends_with_its_unit(tmp_path):
    """A group member no poll saw still ends with its unit at stop."""
    out = tmp_path / "pid"
    run = macrun.Run(tmp_path)
    run._listing = tmp_path / "run.json"  # no watcher thread: nothing but the leader is ever recorded
    p = run.start("session1", ["/bin/sh", "-c", f"sleep 0.2; {PY} -c 'import time; time.sleep(300)' & "
                                                f"echo $! > {out}; exit 0"])
    p.wait()
    member = _pids_one(out)
    try:
        run.stop("session1", 0)
        assert _gone([member])
    finally:
        with contextlib.suppress(OSError):
            os.kill(member, signal.SIGKILL)


def test_a_child_that_left_the_group_just_before_a_stop_ends_too(tmp_path):
    """A child that left its group just before a stop is found by stop's last look and ends with the unit."""
    out = tmp_path / "pid"
    run = macrun.Run(tmp_path)
    run._listing = tmp_path / "run.json"  # no watcher thread: only stop's own look can see the child
    run.start("session1", ["/bin/sh", "-c", f"{PY} -c 'import os,sys,time; os.setsid(); "
                                            f"open(sys.argv[1],\"w\").write(str(os.getpid())); time.sleep(300)' {out} "
                                            "& wait"])
    child = _pids_one(out)
    try:
        run.stop("session1", 1)
        assert _gone([child])
    finally:
        with contextlib.suppress(OSError):
            os.kill(child, signal.SIGKILL)


def _pids_one(path):
    for _ in range(100):
        if path.exists() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError("no pid written")


def test_a_runs_marked_processes_come_with_their_unit():
    """A unit's marker, or an older plain run id, ties a process to its run; another run's, even a prefix, never does."""
    env = {k: v for k, v in os.environ.items() if k != macrun.MARKER}
    values = ["0123456789abcdef", "0123456789abcdef:session2", "0123456789abcdef0", "fedcba9876543210:session2"]
    procs = [subprocess.Popen([PY, "-c", "import time; time.sleep(60)"], env=env | {macrun.MARKER: v}) for v in values]
    try:
        for _ in range(100):  # the environment readable once exec is done
            found = {p.pid: unit for p, unit in macrun._marked("0123456789abcdef")}
            if len(found) == 2:
                break
            time.sleep(0.02)
        assert found == {procs[0].pid: "", procs[1].pid: "session2"}
    finally:
        for p in procs:
            p.kill()
            p.wait()


def test_a_process_whose_environment_cant_be_read_is_skipped(monkeypatch):
    """A process that exits while its environment is read (psutil on macOS raises SystemError) is skipped."""
    from types import SimpleNamespace

    def reaped():
        raise SystemError("<built-in function proc_environ> returned a result with an exception set")
    gone = SimpleNamespace(pid=1, uids=lambda: SimpleNamespace(real=os.getuid()), environ=reaped)
    env = {k: v for k, v in os.environ.items() if k != macrun.MARKER}
    p = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"], env=env | {macrun.MARKER: "0123456789abcdef:wda"})
    try:
        monkeypatch.setattr(psutil, "process_iter", lambda: iter([gone, psutil.Process(p.pid)]))
        for _ in range(100):  # the environment readable once exec is done
            if found := {c.pid: unit for c, unit in macrun._marked("0123456789abcdef")}:
                break
            time.sleep(0.02)
        assert found == {p.pid: "wda"}
    finally:
        p.kill()
        p.wait()


def test_the_listing_follows_a_restarted_units_new_processes(tmp_path):
    """A restarted unit's new set as long as the old one is still written: a hard kill's watcher reads the file."""
    run = macrun.Run(tmp_path)
    run._listing = tmp_path / "run.json"
    run._seen = {"session1": {(1, 1.0)}}
    run._look(False)
    run._seen = {"session1": {(2, 2.0)}}
    run._look(False)
    assert macrun._read(run._listing) == [(2, 2.0)]


def test_the_supervision_check_follows_a_marked_child():
    assert macrun.check() is None


def test_the_supervision_check_waits_for_the_childs_own_environment(monkeypatch):
    """Read right after the start, the child's environment may still be the parent's: the check reads it again."""
    reads, environ = [], psutil.Process.environ

    def early(self):
        reads.append(self.pid)
        return {} if len(reads) <= 2 else environ(self)

    monkeypatch.setattr(psutil.Process, "environ", early)
    assert macrun.check() is None and len(reads) >= 3


def test_a_close_after_a_failed_open_keeps_the_real_error(tmp_path, monkeypatch):
    """A close after a failed open raises nothing and leaves no lock or listing behind."""
    def no_pipe():
        raise OSError("no pipe")

    monkeypatch.setattr(macrun.os, "pipe", no_pipe)
    run = macrun.Run(tmp_path)
    with pytest.raises(OSError, match="no pipe"):
        run.open()
    run.close()
    assert not list(macrun.runs_dir().iterdir())


@macos
@pytest.mark.parametrize("answer", [None, ""])
def test_no_user_temp_folder_is_an_error_not_tmp(monkeypatch, answer):
    """With no user temp folder from macOS it is an error, never a shared /tmp where another user could take the ports."""
    monkeypatch.setattr(macrun.os, "confstr", lambda name: answer)
    macrun.ports_dir.cache_clear()
    try:
        with pytest.raises(OSError, match="temporary folder"):
            macrun.ports_dir()
    finally:
        macrun.ports_dir.cache_clear()
