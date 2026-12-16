import os
import subprocess
import sys
import time

import pytest

from harmonify.agent.hmfy.locks import lock


def hold(path):
    p = subprocess.Popen(
        [sys.executable, "-c",
         "import sys, time; from pathlib import Path; from harmonify.agent.hmfy.locks import lock\n"
         "with lock(Path(sys.argv[1]), 'child'):\n    print('held', flush=True); time.sleep(60)", str(path)],
        stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


def test_lock_freed_when_holder_killed(tmp_path):
    path = tmp_path / "a.lock"
    p = hold(path)
    p.kill()
    p.wait()
    start = time.monotonic()
    with lock(path, "t", wait=2):
        pass
    assert time.monotonic() - start < 2
    with lock(path, "t", wait=0):  # released on a normal exit too (a leak would hold the relay's phone lock)
        pass


def test_lock_busy_after_wait(tmp_path):
    from harmonify.agent.hmfy.locks import held

    path = tmp_path / "a.lock"
    p = hold(path)
    try:
        assert held(path).startswith("harmonify hmfy child, pid ")  # the holder's text stays readable (Windows too)
        with pytest.raises(SystemExit, match=r"BUSY: a\.lock.*child"):
            with lock(path, "t", wait=1):
                pass
    finally:
        p.kill()
        p.wait()


@pytest.mark.symlinks
def test_lock_refuses_symlink(tmp_path):
    (tmp_path / "real").write_text("")
    (tmp_path / "a.lock").symlink_to(tmp_path / "real")
    with pytest.raises(OSError):
        with lock(tmp_path / "a.lock", "t"):
            pass


def test_two_holders_in_one_process_conflict(tmp_path):
    """Locks belong to the open file, not the process: a second take in the same process waits like any other."""
    path = tmp_path / "a.lock"
    with lock(path, "first"):
        with pytest.raises(SystemExit, match="BUSY"):
            with lock(path, "second", wait=0):
                pass


# held()'s probe in a child: the lock shared, one byte on stdout once it holds it, then 20 ms before it lets go
PROBE = """
import os, sys, time
from harmonify.agent.hmfy import locks
fd = os.open(sys.argv[1], os.O_RDONLY)
locks._take(fd, shared=True)
os.write(1, b"x")
time.sleep(0.02)
os.close(fd)  # the hold ends here, not when a busy computer gets round to ending the process
"""


def test_a_probe_in_progress_never_fails_a_take(tmp_path):
    """A status probe holding a lock for a moment never fails a take: lock()'s quick tries outlast it."""
    from harmonify import config
    from harmonify.migration import index, layout

    m = layout.Migration(tmp_path / "A_20261024-100000")
    m.records.mkdir(parents=True)
    takes = [(tmp_path / "a.lock", lambda p: lock(p, "t", wait=0)),
             (config.lock_file(config.SHARED_LOCK), lambda p: index.shared("migrate A")),
             (m.run_lock, lambda p: layout.take_run_lock(m, "t", wait=1))]
    for path, take in takes:
        path.touch()
        probe = subprocess.Popen([sys.executable, "-c", PROBE, str(path)], stdout=subprocess.PIPE)
        assert probe.stdout.read(1) == b"x"  # the probe holds the lock now
        start = time.monotonic()
        with take(path):
            pass
        assert time.monotonic() - start < 0.5, path
        probe.wait()


def test_a_rebuild_is_not_a_run(tmp_path):
    """The report rebuild holds the run lock shared: status sees it free, a run waits, and two rebuilds overlap."""
    from harmonify.agent.hmfy.locks import held
    from harmonify.migration import layout
    from harmonify.report import render
    from test_records import mig

    m = mig(tmp_path)
    p = subprocess.Popen(
        [sys.executable, "-c", "import sys, time; from pathlib import Path; from harmonify.migration import layout\n"
         "with layout.take_run_lock(layout.Migration(Path(sys.argv[1])), 'report', wait=1, shared=True):\n"
         "    print('held', flush=True); time.sleep(1)", str(m.folder)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    assert held(m.run_lock) is None
    start = time.monotonic()
    with layout.take_run_lock(m, "migration run", wait=15):
        assert time.monotonic() - start > 0.3  # it waited for the rebuild
    p.wait()

    fresh, old = m.folder / ".report-x.tmp", m.folder / ".report-y.tmp"
    for f in (fresh, old):
        f.write_text("")
    os.utime(old, (time.time() - 7200,) * 2)
    render.write(m)
    assert fresh.exists() and not old.exists()
