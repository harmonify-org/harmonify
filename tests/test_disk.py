import shutil
import tempfile
from types import SimpleNamespace

import pytest

from harmonify.cli import migrate, migrations
from harmonify.migration import agent_loop, index, layout, log, records
from harmonify.migration.activity import State
from harmonify.system import disk

from test_endings import QUIET, _clock
from test_migrate import Harness, project, tree
from test_records import FINISHES, STEP, FakeRun, mig
from test_wiring import tools_config

LOW = 3_200_000_000
REAL_LOW = disk.low  # conftest fakes it for every other test


def test_one_measure_per_disk(tmp_path, monkeypatch):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    monkeypatch.setattr(disk, "device", {a: 1, b: 1, c: 2}.get)
    measured = []
    monkeypatch.setattr(shutil, "disk_usage", lambda p: measured.append(p) or SimpleNamespace(
        free=LOW if p == tmp_path else 9 * 10**9))
    monkeypatch.setattr(disk.host, "existing", lambda p: tmp_path if p == c else p)
    assert REAL_LOW([a, b, c]) == [(c, LOW)] and measured == [a, tmp_path]


def test_a_small_temp_disk_never_refuses_or_stops(tmp_path, monkeypatch, capsys):
    """A RAM-disk /tmp of half the memory can never hold 5 GB: it must not block every migration."""
    temp = tempfile.gettempdir()
    monkeypatch.setattr(disk, "low", REAL_LOW)
    monkeypatch.setattr(disk, "device", lambda p: 2 if str(p).startswith(temp) else 1)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: SimpleNamespace(free=LOW if str(p).startswith(temp) else
                                                                        9 * 10**9))
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(disk, "low", REAL_LOW)  # the harness fakes it too
    code, out = migrate(project(tmp_path / "Cool"))
    assert code == 0 and migrate.runs, out
    assert not agent_loop._disk_low(migrate.runs[0][0], State(migrate.runs[0][0]))


@pytest.mark.parametrize("second", ["exec sleep 30", QUIET])
def test_low_disk_stops_the_round_as_paused(tmp_path, monkeypatch, second):
    """A disk filling up mid-round must stop cleanly, and never be read as a round that changed nothing: also a
    quiet round that ends between two polls after the disk went low (it would be the second quiet one)."""
    tools_config(tmp_path)  # the rules name the HarmonyOS tools
    m = mig(tmp_path / "Cool_1")
    (m.work / "migrated").mkdir()
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    started = []
    monkeypatch.setattr(disk, "low", lambda paths: [(tmp_path, LOW)] if len(started) == 2 else [])
    # the poll cuts the running round short; a quiet round is left to finish (however slow its shell starts) and
    # the check after it finds the low disk
    monkeypatch.setattr(agent_loop, "DISK_EVERY", 2 if second != QUIET else int(FINISHES / STEP))
    monkeypatch.setattr(agent_loop, "WAIT_STEP", STEP)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: None)
    _clock(monkeypatch)

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            started.append(name)
            self.script = QUIET if len(started) == 1 else second  # a quiet round, then one that runs on or ends
            return super().start(name, argv, **popen)

    state, run = State(m), Run(m.work)
    records.append(m, "run-start", sync=True)
    with log.opened(m):
        outcome = agent_loop._sessions(run, m, "m", (1, "t", "b"), "s", [], "emulator", state)
        agent_loop._end(run, None, m, [], outcome, state)
    assert outcome == ("disk-full", "")
    ends = [r for r in records.read(m) if r["type"] in ("round", "run-end")]
    assert [r.get("exit") for r in ends[:2]] == [0, "disk" if second != QUIET else 0]
    assert (ends[2]["reason"], ends[2]["path"], ends[2]["free"]) == ("disk-full", str(tmp_path), LOW)
    v = index.view(index.add(m, layout.open(m.folder)[1]))
    assert v.detail == "disk-full" and "3.2 GB free on the disk of" in migrations._why(v)  # status says why
    shown = "\n".join(migrate.end_screen(state, outcome))
    assert "at least 6.8 GB" in shown and "Cool_1, 0.0 GB (this migration" in shown and "migrate Cool_1" in shown


def test_start_refused_on_a_low_disk(tmp_path, monkeypatch, capsys):
    """One refusal names the low disk and doctor's ✗ together (fixed in one go), and nothing is downloaded onto
    the disk first."""
    from harmonify import doctor
    from harmonify.cli import migrate as migrate_cli

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(disk, "low", lambda paths: [(tmp_path / "w", LOW)])
    monkeypatch.setattr(migrate_cli, "_android_tools", lambda kind, also: pytest.fail("downloaded onto a low disk"))
    migrate.failures = [doctor.Line("fail", "No password store", "Install one.")]
    code, out = migrate(project(tmp_path / "Cool"))
    assert code == 1 and "has 3.2 GB free" in out and "at least 6.8 GB" in out
    assert "No password store" in out and "2 problems above" in out
    assert migrate.runs == [] and tree(migrate.top) == [] and index.entries() == []


def test_an_account_stop_wins_over_a_low_disk(tmp_path, monkeypatch):
    """Logged out with a full disk: the user must learn they are logged out now, not after freeing space."""
    tools_config(tmp_path)  # the rules name the HarmonyOS tools
    m = mig(tmp_path / "Cool_1")
    (m.work / "migrated").mkdir()
    started = []
    monkeypatch.setattr(disk, "low", lambda paths: [(tmp_path, LOW)] if started else [])
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    auth = ('{"type":"assistant","error":"authentication_failed","message":{"content":[{"type":"text",'
            '"text":"Not logged in · Please run /login"}]}}')

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            started.append(name)
            self.script = f"echo '{auth}'; exit 1"
            return super().start(name, argv, **popen)

    with log.opened(m):
        outcome = agent_loop._sessions(Run(m.work), m, "m", (1, "t", "b"), "s", [], "emulator", State(m))
    assert outcome[0] == "logged-out"
