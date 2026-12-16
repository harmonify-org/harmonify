import hashlib
import json
import os
import re
from datetime import datetime

import pytest

from harmonify import config
from harmonify.migration import agent_loop, index, layout


def test_folder_names_build_and_fit():
    """A wrong rule breaks hvigor (non-ASCII, odd characters) or the room Claude Code's folder name has."""
    when = datetime(2026, 10, 24, 15, 30, 10)
    got = {c[0]: layout.folder_name(c, when) for c in (["记账本", "CoolMall"], ["C", "记账本"], ["a" * 60],
                                                       ["Cool Mall!"])}
    assert got["记账本"] == "CoolMall_20261024-153010" and got["C"] == "App_20261024-153010"
    assert got["a" * 60] == "a" * 40 + "_20261024-153010" and got["Cool Mall!"] == "CoolMall_20261024-153010"
    for name in got.values():
        assert re.fullmatch(r"[A-Za-z0-9_-]{2,40}_\d{8}-\d{6}", name)
        assert all(config.BUILD_PATH_CHAR.fullmatch(c) for c in name)


def _tree(root):
    h = hashlib.sha256()
    for d, dirs, names in sorted(os.walk(root)):
        for n in sorted(dirs + names):
            p = os.path.join(d, n)
            h.update(p.encode())
            if os.path.isfile(p):
                h.update(open(p, "rb").read())
    return h.hexdigest()


def test_refusals_change_nothing(tmp_path):
    old = tmp_path / "Notes"
    (old / "sessions").mkdir(parents=True)
    (old / "JOURNAL.md").write_text("NOT DONE\n")
    (old / "sessions/run.jsonl").write_text('{"type": "run-start"}\n')
    before = _tree(old)
    with pytest.raises(config.ConfigError) as e:
        layout.open(old)
    assert e.value.key == "layout.old" and _tree(old) == before

    m = layout.Migration(tmp_path / "New_20261024-153010")
    m.records.mkdir(parents=True)
    m.record_file.write_text(json.dumps({"format": layout.FORMAT + 1, "harmonify": "0.9.0"}))
    with pytest.raises(config.ConfigError) as e:
        layout.open(m.folder)
    assert e.value.key == "layout.newer" and "0.9.0" in str(e.value.code)

    old = {"format": 1, "id": "x" * 32, "harmonify": "0.2.731"}
    layout.write_record(m, old)
    m.work.mkdir()
    (m.work / "JOURNAL.md").write_text("NOT DONE\n")
    for given in (m.folder, m.work):  # the agent's folder, which the report names, opens its migration
        got, record = layout.open(given)
        assert got.folder == m.folder and record == old  # 0.3 opens 0.2's record silently, without rewriting it
    torn = m.record_file.read_bytes()[:10]  # never half-read
    for bad in (torn, b'{"a":' * 100_000, *(b'{"format": %s}' % f for f in (b"2.0", b"1e400", b"true", b'"2"'))):
        m.record_file.write_bytes(bad)
        with pytest.raises(config.ConfigError) as e:
            layout.open(m.folder)
        assert e.value.key == "layout.not_migration", bad[:20]


def test_paths_that_arent_utf8_round_trip(tmp_path):
    """A folder name that isn't valid UTF-8 round-trips through the migration record and config.json."""
    odd = "/src/Di\udce4ry"  # os.fsdecode(b"/src/Di\xe4ry") on POSIX; a lone surrogate on Windows
    m = layout.Migration(tmp_path / "Diary_20261016-100000")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "project": odd})
    assert layout.open(m.folder)[1]["project"] == odd
    config.update(lambda data: data.update(java_home=odd))
    assert config.value("java_home") == odd


@pytest.mark.parametrize("writable", [True, False])
def test_a_0_2_migration_is_marked_before_the_sandbox_can_run(tmp_path, monkeypatch, capsys, writable):
    """An old-format migration opens unchanged and is marked before any round; a failed save starts nothing."""
    m = layout.Migration(tmp_path / "Saved_20261101-100000")
    m.records.mkdir(parents=True)
    m.work.mkdir()
    old = {"format": 1, "harmonify": "0.2.731", "id": "x" * 32, "app": "Saved", "future": {"keep": [1, 2]}}
    layout.write_record(m, old)
    assert layout.open(m.folder)[1] == old
    started = []
    monkeypatch.setattr(agent_loop, "_sweep_left", lambda m: None)
    monkeypatch.setattr(agent_loop, "_version", lambda: "0.3.0")

    def fail(*a):
        raise OSError("disk full")

    def prepare():
        layout.write_record(m, old | {"reconciled": True})  # the continued run's existing preparation saves first
        if not writable:
            monkeypatch.setattr(layout, "write_record", fail)
        return []

    def run(*a, **k):
        current = layout.open(m.folder)[1]
        assert current == old | {"format": layout.OPEN_FORMAT, "harmonify": "0.3.0", "reconciled": True}  # not 3
        with monkeypatch.context() as older:
            older.setattr(layout, "FORMAT", 1)  # 0.2's existing reader and migration-list gate
            with pytest.raises(config.ConfigError) as e:
                layout.open(m.folder)
            assert e.value.key == "layout.newer"
            entry = index.add(m, current)
            assert next(v for v in index.views() if v.entry.id == entry.id).state == "newer"
        started.append(True)
        return "paused", ""

    monkeypatch.setattr(agent_loop, "_run", run)
    if writable:
        assert agent_loop.run(m, old, None, "", prepare=prepare) == ("paused", "")
        assert started == [True]
    else:
        with pytest.raises(OSError, match="disk full"):
            agent_loop.run(m, old, None, "", prepare=prepare)
        assert not started and layout.open(m.folder)[1] == old | {"reconciled": True}
    assert capsys.readouterr() == ("", "")
