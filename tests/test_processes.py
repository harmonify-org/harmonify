import os
import signal
import subprocess
import sys
import time

import psutil
import pytest
from conftest import REAL_XDG_RUNTIME_DIR

from harmonify.system import processes
from harmonify.system.processes import Run


def _user_systemd() -> bool:
    try:
        env = {**os.environ, "XDG_RUNTIME_DIR": REAL_XDG_RUNTIME_DIR or ""}
        return subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "true"], env=env,
                              capture_output=True).returncode == 0
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _user_systemd(), reason="needs a systemd user session")

# a child harmonify: opens a Run (without its leftover sweep with "nosweep"), starts a sleep, prints its PIDs, waits
CHILD = """
import subprocess, sys, time
from pathlib import Path
from harmonify.system import processes
if "nosweep" in sys.argv[2:]:
    processes.sweep_namespace = lambda: None
r = processes.Run(Path(sys.argv[1]))
r.open()
p = r.start("session1", ["sh", "-c", "echo up; exec sleep 300"], stdout=subprocess.PIPE)
assert p.stdout.readline() == b"up\\n"  # its scope exists: systemd-run execs only after starting it
print(p.pid, r._watcher.pid, flush=True)
time.sleep(300)
"""


@pytest.fixture(autouse=True)
def started(isolate, monkeypatch, tmp_path):
    """The real user bus for this test; afterwards ends what the test started: recorded processes, then its
    own namespace's units (each test has its own settings folder, so its own <top>)."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", REAL_XDG_RUNTIME_DIR or "")
    top = processes.top()
    procs: list[psutil.Process] = []
    yield procs
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    for _, name in processes.run_slices(top):
        processes._kill(name)


def units() -> str:
    """This test's namespace's loaded units: nothing may stay listed after a run, not even an empty slice."""
    return processes._systemctl("list-units", "--all", "--plain", "--no-legend", f"{processes.top()}*").strip()


def alive(p: psutil.Process) -> bool:
    try:  # a killed process passes through zombie (Z) and dead (X, being reaped) before it is gone
        return p.is_running() and p.status() not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD)
    except psutil.NoSuchProcess:
        return False


def all_gone(ps, within: float) -> bool:
    end = time.monotonic() + within
    while any(map(alive, ps)):
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
    return True


def child(tmp_path, name, procs, *flags, env=None):
    work = tmp_path / name
    work.mkdir()
    c = subprocess.Popen([sys.executable, "-c", CHILD, str(work), *flags], stdout=subprocess.PIPE, text=True,
                         env=env)
    procs.append(psutil.Process(c.pid))
    sleep, watcher = (psutil.Process(int(x)) for x in c.stdout.readline().split())
    procs += [sleep, watcher]
    return work, c, sleep, watcher


def test_stop_ends_whole_tree(tmp_path, started):
    # a session ignoring SIGTERM, with a setsid child, a double-forked one, and one that moves itself into a non-unit
    # cgroup of its session slice
    script = ('trap "" TERM; sleep 300 & echo $!; setsid sleep 300 & echo $!; (sleep 300 & echo $!); '
              'cg="$1$(sed -n "s/^0:://p" /proc/self/cgroup)"; cg="${cg%/*}/x"; mkdir "$cg"; '
              'sh -c \'echo $$ > "$1/cgroup.procs"; echo $$; exec sleep 300\' _ "$cg" & wait')
    run = Run(tmp_path)
    run.open()
    p = run.start("session1", ["sh", "-c", script, "_", str(processes._cgroup_root())], stdout=subprocess.PIPE,
                  text=True)
    pids = [p.pid] + [int(p.stdout.readline()) for _ in range(4)]
    ps = [psutil.Process(pid) for pid in pids]
    started += ps
    assert all(map(alive, ps))
    assert any(open(f"/proc/{pid}/cgroup").read().strip().endswith("/x") for pid in pids)
    run.stop("session1", grace=1)
    assert not any(map(alive, ps))
    ours = {p.pid, run._watcher.pid}
    run.close()
    assert not {c.pid for c in psutil.Process().children()} & ours  # reaped: no zombie, no watcher left
    assert units() == ""


def test_a_missing_program_fails_the_start(tmp_path, started):
    """A program systemd-run can't find fails the start, as on macOS and Windows, instead of looking like a crash."""
    run = Run(tmp_path)
    run.open()
    try:
        with pytest.raises(FileNotFoundError):
            run.start("inventory1", [str(tmp_path / "no-such-claude")], stdout=subprocess.PIPE)
    finally:
        run.close()


def test_sigterm_before_kill(tmp_path, started):
    marker = tmp_path / "term"
    run = Run(tmp_path)
    run.open()
    p = run.start("session1", ["sh", "-c", 'trap \'echo x > "$1"; exit 0\' TERM; echo ready; sleep 300 & wait',
                               "_", str(marker)], stdout=subprocess.PIPE, text=True)
    started.append(psutil.Process(p.pid))
    assert p.stdout.readline().strip() == "ready"
    run.stop("session1", grace=2)
    assert marker.exists()
    run.close()


def test_stop_bounded_when_systemd_hangs(tmp_path, started, monkeypatch, capsys):
    run = Run(tmp_path)
    run.open()
    started.append(psutil.Process(run.start("session1", ["sleep", "300"]).pid))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/systemctl").write_text("#!/bin/sh\nexec sleep 30\n")
    (tmp_path / "bin/systemctl").chmod(0o755)
    with monkeypatch.context() as m:  # undone before the fixture's cleanup, which needs the real systemctl
        m.setattr(processes, "TIMEOUT", 0.5)
        m.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
        start = time.monotonic()
        run.stop("session1", grace=0.5)
        run.close()
        assert time.monotonic() - start < 5
    assert "TimeoutExpired" in capsys.readouterr().err


def test_watcher_ends_run_when_starter_killed(tmp_path, started):
    _, c, sleep, watcher = child(tmp_path, "a", started)
    c.kill()
    c.wait()
    assert all_gone([sleep, watcher], within=5)

    # a slow old watcher must not end a new run of the same migration: each start has its own run slice
    work, c, _, watcher = child(tmp_path, "b", started)
    watcher.send_signal(signal.SIGSTOP)
    c.kill()
    c.wait()
    run = Run(work)
    run.open()
    new = psutil.Process(run.start("session1", ["sleep", "300"]).pid)
    started.append(new)
    watcher.send_signal(signal.SIGCONT)
    assert all_gone([watcher], within=5)
    assert alive(new)
    run.close()


def test_open_ends_every_leftover_of_its_namespace(tmp_path, started, monkeypatch):
    """Run.open ends every leftover run slice of its own settings folder's namespace, and none of another's."""
    def leftover(name, *flags):  # its starter and watcher killed outright: the watcher first, else it cleans up
        work, c, sleep, watcher = child(tmp_path, name, started, *flags)
        watcher.kill()
        c.kill()
        c.wait()
        assert all_gone([watcher], within=5)
        assert alive(sleep)
        return work, sleep

    work, own = leftover("own")
    _, other = leftover("other", "nosweep")  # its start would end "own" first
    cfg2 = tmp_path / "config2"
    _, c, live, _ = child(tmp_path, "live", started, env=os.environ | {"HARMONIFY_CONFIG_DIR": str(cfg2)})
    try:
        run = Run(work)
        run.open()
        assert not alive(own) and not alive(other)
        assert alive(live)  # another settings folder's run
        run.close()
    finally:
        c.kill()
        c.wait()
        with monkeypatch.context() as m:  # the fixture's cleanup covers only this test's own namespace
            m.setenv("HARMONIFY_CONFIG_DIR", str(cfg2))
            processes.sweep_namespace()
    assert units() == ""
