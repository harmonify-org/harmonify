import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harmonify import cli, config, terminal
from harmonify.cli import migrations
from harmonify.cli import remove as remove_command
from harmonify.migration import finish, fix, index, layout, records
from harmonify.system import files

from conftest import denied
from test_index import end, hold, make


def _remove(name):
    entry = migrations.pick(name, "remove")
    remove_command.remove(entry, index.view(entry))


def _warned(monkeypatch, v):
    """The warnings under remove's question for `v` (answered No)."""
    said = []
    with monkeypatch.context() as mp:
        mp.setattr(terminal, "confirm", lambda q, **k: said.extend(k["warn"]) or False)
        assert not remove_command._ask(v)
    return "\n".join(said).replace(terminal.BREAK, "")


def _tomb(m):
    return m.folder.parent / f".{m.name}.removing"


@pytest.mark.symlinks
@pytest.mark.posix  # POSIX modes and a 1,100-level tree; Windows: test_windows_remove_in_use_then_finished
def test_deletes_all_of_it_only_it(tmp_path, monkeypatch, capsys):
    """Removes the whole folder (read-only, unenterable, 1,100 levels, a non-UTF-8 name) and its entry, never link targets."""
    config.config_dir()
    m = make("Diäry_20261024-100000" if sys.platform == "darwin" else os.fsdecode(b"Di\xe4ry_20261024-100000"))  # APFS: UTF-8
    source = m.work / "source"
    locked = source / "app" / "locked"
    locked.mkdir(parents=True)
    (locked / "Main.kt").write_text("x")
    locked.chmod(0o100)  # neither readable nor writable
    (source / "app").chmod(0o555)
    source.chmod(0o555)
    fd = os.open(m.work, os.O_RDONLY)
    for _ in range(1100):  # deeper than Python recurses and, as one path, longer than PATH_MAX (4,096 on Linux)
        os.mkdir("deep", dir_fd=fd)
        fd, old = os.open("deep", os.O_RDONLY, dir_fd=fd), fd
        os.close(old)
    os.close(fd)
    odd_modes = []
    for mode in (0o644, 0o400, 0o600):  # readable or not, never enterable, each holding a folder
        d = m.work / f"m{mode:o}"
        (d / "sub").mkdir(parents=True)
        (d / "sub" / "f").write_text("x")
        d.chmod(mode)
        odd_modes.append(d)
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "f").write_text("kept")
    (tmp_path / "keep.txt").write_text("kept")
    (m.work / "to_dir").symlink_to(tmp_path / "keep")
    (m.work / "to_file").symlink_to(tmp_path / "keep.txt")
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)  # answered yes
    swept = []
    monkeypatch.setattr(remove_command.processes, "sweep_namespace", lambda: swept.append(1))
    try:
        assert cli.main(["remove", m.name]) == 0, capsys.readouterr().err
        assert swept and "is removed" in capsys.readouterr().out
        assert not os.path.lexists(m.folder) and not os.path.lexists(_tomb(m))
        assert (tmp_path / "keep" / "f").read_text() == "kept" and (tmp_path / "keep.txt").read_text() == "kept"
        assert index.entries() == []
    finally:  # a failed run must not leave folders pytest can't delete
        for d in (source, source / "app", locked, *odd_modes):
            if d.exists():
                d.chmod(0o700)


@pytest.mark.posix  # the .removing rename; Windows deletes in place
def test_interrupted_then_repeated(tmp_path, monkeypatch, capsys):
    """A killed delete shows missing with its leftover; the next remove finishes it and the one after changes nothing."""
    config.config_dir()
    m = make("Cool_20261024-100000")
    (m.work / "source").mkdir(parents=True)
    (m.work / "source" / "a.kt").write_text("x")
    other = make("Note_20261024-090000")
    real = files.remove_tree

    def killed(path):
        if not os.path.lexists(path):
            return real(path)
        real(path / "harmonify-data" / "work")
        raise RuntimeError("killed")

    with monkeypatch.context() as mp, pytest.raises(RuntimeError):  # not undo(): it would undo the isolation too
        mp.setattr(files, "remove_tree", killed)
        _remove(m.name)
    assert {v.entry.name: v.state for v in index.views()} == {m.name: "missing", other.name: "stopped"}
    assert os.path.isdir(_tomb(m))
    entry = index.find(m.name)[0]
    assert "partly deleted. harmonify will finish deleting it" in _warned(monkeypatch, index.view(entry))
    with monkeypatch.context() as mp:
        mp.setattr(files, "remove_tree", lambda path: None)  # a delete that left it there without an error
        with pytest.raises(config.ConfigError) as e:
            _remove(m.name)
        assert e.value.key == "remove.partly" and index.find(m.name) == [entry] and os.path.isdir(_tomb(m))

    _remove(str(m.folder))  # missing: found by its stored folder
    assert not os.path.lexists(_tomb(m)) and [e.name for e in index.entries()] == [other.name]
    assert "forgotten" in capsys.readouterr().out

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    before = (config.config_path() / index.INDEX).read_bytes()
    assert cli.main(["remove", m.name]) == 1
    assert f"No migration named {m.name}" in capsys.readouterr().err
    assert (config.config_path() / index.INDEX).read_bytes() == before and other.record_file.is_file()

    away = layout.Migration(tmp_path / "drive" / "Away_20261024-080000")  # unavailable: forgotten, nothing touched
    away.records.mkdir(parents=True)
    layout.write_record(away, {"format": 1, "id": "away", "app": "Away", "created": "2026-10-24T08:00:00Z"})
    index.find(str(away.folder))
    (tmp_path / "drive").rename(tmp_path / "unplugged")
    _remove(str(away.folder))  # by its stored folder too
    assert [e.name for e in index.entries()] == [other.name]
    assert (tmp_path / "unplugged" / away.name / "harmonify-data/records/migration.json").is_file()


WAITER = """
import sys
from pathlib import Path
from harmonify import config
from harmonify.migration import layout
print("waiting", flush=True)
try:
    with layout.take_run_lock(layout.Migration(Path(sys.argv[1])), "migration run", 15):
        print("running")
except config.ConfigError as e:
    print(e.key)
"""


def test_never_another_folder(tmp_path, monkeypatch, capsys):
    """remove refuses another migration's folder, a running one and locks it can't open; it warns before a worked copy."""
    config.config_dir()
    top = Path(os.path.realpath(config.migrations_dir()))
    swapped = make("Cool_20261024-100000")
    entry = index.find(str(swapped.folder))[0]
    v = index.view(entry)
    layout.write_record(swapped, json.loads(swapped.record_file.read_text()) | {"id": "another"})
    with pytest.raises(config.ConfigError) as e:
        remove_command.remove(entry, v)
    assert e.value.key == "remove.not_this" and swapped.record_file.is_file()

    dup = make("Dup_20261024-100000")
    (dup.work / "migrated").mkdir(parents=True)
    (dup.work / "migrated" / "build-profile.json5").write_text("{}")  # the template only: no warning
    assert "migrated HarmonyOS project" not in _warned(monkeypatch, index.view(index.find(dup.name)[0]))
    records.append(dup, "round", n=1)  # worked on: its project now holds the user's migration
    copy = top / "Dup_20261024-100001"
    shutil.copytree(dup.folder, copy, symlinks=True)
    entry = index.find(str(copy))[0]
    assert index.view(entry).state == "duplicate"
    assert f"This deletes your migrated HarmonyOS project at {copy / 'harmonify-data/work/migrated'}" in \
        _warned(monkeypatch, index.view(entry))  # whatever the state
    remove_command.remove(entry, index.view(entry))
    assert not os.path.lexists(copy)
    left = index.view(index.find(dup.name)[0])
    assert (left.entry.folder, left.state, left.twin) == (dup.folder, "stopped", None)
    finish.finish(dup)  # step 8: the project moves to the top; work/migrated is gone, the warning stays
    assert f"This deletes your migrated HarmonyOS project at {dup.folder / 'Dup-HarmonyOS'}" in \
        _warned(monkeypatch, index.view(index.find(dup.name)[0]))
    records.append(dup, "run-end", sync=True, reason="done")
    fix.start(dup, account=False)  # a fix: the AI works on a copy, the finished project stays at the top
    assert f"This deletes your migrated HarmonyOS project at {dup.folder / 'Dup-HarmonyOS'}" in \
        _warned(monkeypatch, index.view(index.find(dup.name)[0]))

    busy = make("Busy_20261024-100000")
    child = hold(busy.folder, "shared", "run")  # a run: index.delete (no shared lock) still meets its run lock
    try:
        with pytest.raises(config.ConfigError) as e:
            index.delete(index.find(busy.name)[0])
        assert e.value.key == "lock.migration_running" and busy.record_file.is_file()
        with monkeypatch.context() as mp:
            mp.setattr(terminal, "is_interactive", lambda: True)
            for name in (busy.name, dup.name):  # it, or any other while it runs
                assert cli.main(["remove", name]) == 1
                assert f"can't remove anything while {busy.name} is running" in capsys.readouterr().err
    finally:
        end(child)

    waiter = []

    def start_waiter(*args):  # first called under the run lock, before the rename (Windows: the delete in place)
        if not waiter:
            p = subprocess.Popen([sys.executable, "-c", WAITER, str(busy.folder)], stdout=subprocess.PIPE, text=True)
            assert p.stdout.readline() == "waiting\n"
            waiter.append(p)
            time.sleep(0.5)  # opened the lock file and is polling
        files_remove_tree(*args)

    files_remove_tree = files.remove_tree
    with monkeypatch.context() as mp:
        mp.setattr(files, "remove_tree", start_waiter)
        index.delete(index.find(busy.name)[0])
    out = waiter[0].stdout.read()  # not communicate(): it drops an answer the readline above already took from the pipe
    waiter[0].wait(30)
    assert out.split() == ["layout.deleted"] and not os.path.lexists(busy.folder)

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)  # answered yes: refused before the question
    with denied(config.config_path(), 0o500, "W"):
        before = (config.config_path() / index.INDEX).read_bytes()
        assert cli.main(["remove", dup.name]) == 1
        assert "can't write to" in capsys.readouterr().err
        assert dup.record_file.is_file() and (config.config_path() / index.INDEX).read_bytes() == before
    shared = config.lock_file(config.SHARED_LOCK)
    shared.touch()
    with denied(shared, 0, "W"):  # a lock file harmonify can't open: keyed, no traceback
        assert cli.main(["remove", dup.name]) == 1
        assert f"can't write to {shared}" in capsys.readouterr().err and dup.record_file.is_file()


@pytest.mark.symlinks
@pytest.mark.posix  # the descriptor walk
def test_a_folder_swapped_for_a_link_mid_delete(tmp_path, monkeypatch):
    """A folder swapped for a link mid-delete: only the link goes; nothing outside is deleted or has its mode changed."""
    victim = tmp_path / "victim"
    (victim / "deep").mkdir(parents=True)
    (victim / "deep" / "project.kt").write_text("kept")
    victim.chmod(0o500)
    modes = {p: p.stat().st_mode for p in (victim, victim / "deep", victim / "deep" / "project.kt")}
    top = tmp_path / ".X.removing"
    for name in ("locked", "listed"):
        (top / name / "inner").mkdir(parents=True)
    (top / "locked").chmod(0o000)

    def swap(name):
        (top / name).chmod(0o700)
        (top / name).rename(tmp_path / f"moved-{name}")  # as an attacker with write access to the folder would
        (top / name).symlink_to(victim)

    real_own, real_scandir = files._own_mode, os.scandir

    def own_mode(parent, name, on):  # the 000 folder, just before its permission fix
        if name == "locked" and not os.path.islink(top / name):
            swap(name)
        return real_own(parent, name, on)

    def scandir(fd):  # the top folder listed, then its sub-folder swapped
        out = list(real_scandir(fd))
        if any(e.name == "listed" for e in out) and not os.path.islink(top / "listed"):
            swap("listed")
        return contextlib.nullcontext(out)

    try:
        with monkeypatch.context() as mp:
            mp.setattr(files, "_own_mode", own_mode)
            mp.setattr(os, "scandir", scandir)
            files.remove_tree(top)
        assert not os.path.lexists(top)
        assert {p: p.stat().st_mode for p in modes} == modes and (victim / "deep" / "project.kt").read_text() == "kept"
    finally:
        victim.chmod(0o700)


@pytest.mark.linux  # a bind mount
def test_never_inside_a_bind_mount(monkeypatch):
    """A bind mount inside the migration is never entered: nothing in it is deleted, the entry stays, the text names it."""
    config.config_dir()
    m = make("Cool_20261024-100000")
    mounted = m.work / "source" / "shared"
    (mounted / "deep").mkdir(parents=True)
    (mounted / "deep" / "Main.kt").write_text("kept")
    fd = os.open(m.work, os.O_RDONLY)
    try:
        real = files._mount_id(fd)
    finally:
        os.close(fd)
    assert real is not None  # the seam reads the mount id here; otherwise the check would never fire

    def mount_id(fd):  # what /proc reports for a bind mount: another id for the folder and below
        return real + 1 if os.readlink(f"/proc/self/fd/{fd}").endswith("/shared") else real

    entry = index.find(m.name)[0]
    with monkeypatch.context() as mp:
        mp.setattr(files, "_mount_id", mount_id)
        with pytest.raises(config.ConfigError) as e:
            index.delete(entry)
    assert e.value.key == "remove.mounted" and e.value.params["path"] == str(_tomb(m) / mounted.relative_to(m.folder))
    assert (_tomb(m) / mounted.relative_to(m.folder) / "deep" / "Main.kt").read_text() == "kept"
    assert index.find(m.name) == [entry]
    _remove(m.name)  # unmounted: the next remove finishes it
    assert not os.path.lexists(_tomb(m)) and index.entries() == []


@pytest.mark.windows
def test_windows_remove_in_use_then_finished(tmp_path):
    """On Windows a file open elsewhere keeps the entry and is named; once closed, the next remove finishes."""
    import _winapi

    from harmonify.system import win32

    config.config_dir()
    m = make("Cool_20261024-100000")
    (m.work / "source").mkdir(parents=True)
    (m.work / "source" / "a.kt").write_text("x")
    (m.work / "source" / "a.kt").chmod(0o444)
    deep = m.work / "migrated" / ("d" * 100) / ("e" * 100) / ("f" * 100)
    os.makedirs(win32.long_path(deep))
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "marker").write_text("kept")
    _winapi.CreateJunction(str(tmp_path / "outside"), str(m.work / "to_outside"))
    report = m.folder / layout.REPORT
    held = open(report, "w")
    try:
        with pytest.raises(config.ConfigError) as e:
            index.delete(index.find(m.name)[0])
        assert e.value.key == "remove.in_use" and e.value.params["path"] == str(report)
        assert m.record_file.is_file() and index.find(m.name)  # still there: the next remove finishes it
    finally:
        held.close()
    index.delete(index.find(m.name)[0])
    assert not os.path.lexists(m.folder) and index.entries() == []
    assert (tmp_path / "outside" / "marker").read_text() == "kept"


@pytest.mark.windows
def test_windows_remove_killed_after_the_record(tmp_path):
    """A Windows remove killed after migration.json leaves only records/run.lock; forgetting it deletes that too."""
    config.config_dir()
    m = make("Cool_20261024-100000")
    entry = index.find(m.name)[0]
    (m.records / "run.lock").write_text("harmonify hmfy remove, pid 1\n")
    m.record_file.unlink()
    assert index.view(entry).state == "missing"
    index.delete(entry, folder=False)
    assert not os.path.lexists(m.folder) and index.entries() == []
    for i, keep in enumerate((2, 1, 0)):  # stopped later (a busy folder): shorter leftovers, down to the empty folder
        m = make(f"Cool_20261024-10000{i + 1}")
        entry = index.find(m.name)[0]
        files.remove_tree(m.folder)
        m.folder.joinpath(*[layout.DATA, "records"][:keep]).mkdir(parents=True)
        assert index.view(entry).state == "missing"
        index.delete(entry, folder=False)
        assert not os.path.lexists(m.folder) and index.entries() == []


def test_remove_keeps_the_data_loss_line_visible(tmp_path, monkeypatch):
    """The data-loss line stays on screen under the question, and No is the default, so Enter alone deletes nothing."""
    from test_terminal import on_screen, plain

    for var in ("USERPROFILE", "HOME"):  # the folder shows as ~/p/... (Windows: from USERPROFILE), on one row
        monkeypatch.setenv(var, str(tmp_path))
    config.config_dir()
    m = make("Fossify_20261101-090000")
    records.append(m, "run-start", sync=True)
    records.append(m, "round", n=1)
    records.append(m, "run-end", sync=True, reason="stopped")
    (m.work / "migrated").mkdir(parents=True)
    (m.work / "migrated" / "Index.ets").write_text("x")
    screen = on_screen(monkeypatch, ["enter"])
    assert cli.main(["remove", m.name]) == 1 and m.record_file.is_file()
    shot = next(s for s in screen.shots if any("Delete" in row for row in s))
    shown = [plain(row).strip() for row in shot]
    assert shown[shown.index(f"Delete {m.name}?") + 1:][:4] == [
        "", f"· Deletes {terminal.short_path(m.folder)} and harmonify's records of it.",
        "· It was stopped, so its progress is lost. This can't be undone.", ""], shown
    assert "\x1b[7m" in next(row for row in shot if "2  No" in row)
