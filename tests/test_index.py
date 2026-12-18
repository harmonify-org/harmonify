import contextlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from harmonify import config
from harmonify.cli import install
from harmonify.agent.hmfy import locks
from harmonify.migration import index, layout, records
from harmonify.migration.layout import Migration
from harmonify.messages import printable, t
from harmonify.system import files
from harmonify.toolchain import paths

# a child harmonify holding the shared lock ("shared") and/or a migration's run lock ("run") until killed
HOLD = """
import contextlib, os, sys, time
from pathlib import Path
from harmonify.migration import index, layout
with contextlib.ExitStack() as stack:
    if "shared" in sys.argv[2:]:
        stack.enter_context(index.shared("migrate " + Path(sys.argv[1]).name))
    if "run" in sys.argv[2:]:
        stack.enter_context(layout.take_run_lock(layout.Migration(Path(sys.argv[1])), "migration run", 1))
    print("held", os.getpid(), flush=True)
    time.sleep(60)
"""


def hold(folder, *what):
    p = subprocess.Popen([sys.executable, "-c", HOLD, str(folder), *what], stdout=subprocess.PIPE, text=True)
    said, pid = p.stdout.readline().split()
    assert said == "held"
    p.holder = int(pid)  # Windows: a venv's python.exe starts the real one as its child
    return p


def end(p):
    """Ends the holder and waits until its locks are free: on Windows the venv's python.exe is a launcher, and the
    real holder (p.holder), its child, dies a moment after the launcher is killed."""
    import psutil

    try:
        holder = psutil.Process(p.holder)
    except psutil.Error:
        holder = None
    p.kill()
    p.wait()
    if holder is not None and holder.pid != p.pid:
        with contextlib.suppress(psutil.Error):
            holder.kill()
            holder.wait(30)


def make(name, *, created="2026-10-24T10:00:00Z"):
    m = Migration(Path(os.path.realpath(config.private_dir(config.migrations_dir()))) / name)  # as the scan names it
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": uuid.uuid4().hex, "app": name.split("_")[0],
                            "created": created})
    return m


def states():
    return {v.entry.folder: (v.state, v.detail, v.twin) for v in index.views()}


def test_states(tmp_path):
    """Each state comes from the migration's own records and run lock; moves, copies and ghosts are followed."""
    config.config_dir()  # the index is saved only into an existing settings folder
    top = Path(os.path.realpath(config.migrations_dir()))
    a = make("Cool_20261024-100000")
    records.append(a, "run-start", sync=True)
    c = hold(a.folder, "run")
    assert states() == {a.folder: ("running", "", None)}
    end(c)  # SIGKILL: the kernel frees the lock, the fsynced run-start stays
    assert states() == {a.folder: ("stopped", "interrupted", None)}
    records.append(a, "run-end", sync=True, reason="done")
    assert states() == {a.folder: ("done", "finished", None)}

    b = Migration(top / "Cool_20261024-100001")
    a.folder.rename(b.folder)  # inside the migrations folder: a move, one entry
    assert states() == {b.folder: ("done", "finished", None)}
    c = hold(b.folder, "run")
    a = Migration(top / "Cool_20261024-100002")
    if os.name == "nt":  # Windows can't rename a folder with a file open inside: renamed, then run
        end(c)
        files.replace(b.folder, a.folder)  # retried: the killed holder's handle closes a moment later
        c = hold(a.folder, "run")
    else:
        b.folder.rename(a.folder)  # renamed while running: the lock moved with it
    assert states() == {a.folder: ("running", "", None)}
    end(c)

    out = tmp_path / "elsewhere"
    out.mkdir()
    files.replace(a.folder, out / a.name)  # retried: on Windows the ended holder's handle closes a moment later
    assert states() == {a.folder: ("missing", "", None)}
    (out / a.name).rename(a.folder)
    assert states() == {a.folder: ("done", "finished", None)}
    top.rename(tmp_path / "unplugged")
    assert states() == {a.folder: ("unavailable", "", None)}
    (tmp_path / "unplugged").rename(top)
    record = json.loads(a.record_file.read_text())
    layout.write_record(a, record | {"format": layout.FORMAT + 1, "harmonify": "9.0"})
    assert states() == {a.folder: ("newer", "9.0", None)}
    layout.write_record(a, record)

    d = make("Note_20261024-110000", created="2026-10-24T11:00:00Z")
    records.append(d, "run-start", sync=True)
    records.append(d, "run-end", sync=True, reason="cap")
    copy = Migration(top / "Note_20261024-110001")
    shutil.copytree(d.folder, copy.folder, symlinks=True)
    want = {a.folder: ("done", "finished", None), d.folder: ("duplicate", "", copy.folder),
            copy.folder: ("duplicate", "", d.folder)}
    assert states() == want
    assert [e.folder for e in index.entries()][0] in (d.folder, copy.folder)  # newest first
    c = hold(d.folder, "run")  # running beats duplicate; the copy's own lock is free
    assert states() == want | {d.folder: ("running", "", copy.folder)}
    end(c)
    files.remove_tree(d.folder)  # the original deleted by hand: the copy is it now
    assert states() == {a.folder: ("done", "finished", None), copy.folder: ("stopped", "cap", None)}
    assert len(json.loads((config.config_path() / index.INDEX).read_text())["migrations"]) == 2

    # one path, one entry, of the id now there: a folder deleted by hand and another renamed onto its path, then a swap
    pad = make("Pad_20261024-120000", created="2026-10-24T12:00:00Z")
    ids = {f: json.loads(Migration(f).record_file.read_text())["id"] for f in (a.folder, copy.folder)}
    index.entries()
    files.remove_tree(pad.folder)
    a.folder.rename(pad.folder)
    assert {(e.id, e.folder) for e in index.entries()} == {(ids[a.folder], pad.folder), (ids[copy.folder], copy.folder)}
    assert index.add(*layout.open(pad.folder)).id == ids[a.folder]
    pad.folder.rename(out / "swap")
    copy.folder.rename(pad.folder)
    (out / "swap").rename(copy.folder)
    assert {(e.id, e.folder) for e in index.entries()} == {(ids[a.folder], copy.folder), (ids[copy.folder], pad.folder)}
    twin = Migration(top / "Note_20261024-110002")
    shutil.copytree(copy.folder, twin.folder, symlinks=True)  # the loop's duplicate refusal sees it
    assert index.twin(index.add(*layout.open(copy.folder))) == twin.folder


def test_list_and_status_open_the_page_in_a_terminal_and_print_into_a_pipe(tmp_path, monkeypatch, capsys):
    """In a terminal with a window for it both are the page to look around in, status with the cursor on its
    migration; a pipe, a file or a small window gets the printed lines as before."""
    from harmonify.cli import list as list_command
    from harmonify.cli import migrations, status

    make("Old_20261024-100000"), make("New_20261025-100000", created="2026-10-25T10:00:00Z")
    opened = []
    monkeypatch.setattr(migrations, "browse", lambda views, chosen=0: opened.append(
        ([v.entry.name for v in views], chosen)) or views[0])  # left with the cursor on the newest
    assert list_command.run([]) == 0 and status.run(["Old_20261024-100000"]) == 0
    printed = capsys.readouterr().out
    assert not opened and "New_20261025-100000" in printed and "Old_20261024-100000" in printed  # pytest's pipe
    monkeypatch.setattr(migrations, "screen_fits", lambda: True)
    assert list_command.run([]) == 0 and status.run(["Old_20261024-100000"]) == 0
    names = ["New_20261025-100000", "Old_20261024-100000"]
    printed = capsys.readouterr().out  # after the page: the list's lines, and the lines of the one it was left on
    assert opened == [(names, 0), (names, 1)] and printed.count("NAME") == 1
    assert printed.split("NAME")[1].count("New_20261025-100000") >= 2 and t("status.no_share") in printed


def test_the_page_follows_a_migration_renamed_or_removed_while_it_is_open(monkeypatch):
    """The page reads its migrations again as it stays open: one renamed meanwhile (what its "rename folder" mark
    asks for) shows under its new name, and one whose folder is gone says so."""
    from harmonify import terminal
    from harmonify.cli import migrations

    old, new = make("Old_20261024-100000"), make("New_20261025-100000", created="2026-10-25T10:00:00Z")
    moved = old.folder.with_name("Renamed_20261024-100000")
    listed = []

    def page(*a, **kw):  # the page's own reads, with what the customer does between them
        for act in (lambda: None, lambda: old.folder.rename(moved), lambda: shutil.rmtree(new.folder)):
            act()
            listed.append(a[4]())
        return 0

    monkeypatch.setattr(terminal, "browse", page)
    left_on = migrations.browse(index.views())
    assert "Old_20261024-100000" in listed[0][1][0] and "Renamed_20261024-100000" in listed[1][1][0], listed
    assert "✗" in listed[2][0][0] and left_on.state == "missing", listed
    copy = moved.with_name("Copy_20261024-100001")  # a copy shares its original's id: deleted, it is not the original twice
    shutil.copytree(moved, copy)
    listed.clear()

    def page_with_a_copy(*a, **kw):
        for act in (lambda: None, lambda: shutil.rmtree(copy)):
            act()
            listed.append(a[4]())
        return 0

    monkeypatch.setattr(terminal, "browse", page_with_a_copy)
    migrations.browse([v for v in index.views() if v.entry.folder in (moved, copy)])
    names = [text for text, _ in listed[1]]
    assert sum("Renamed_20261024-100000" in n for n in names) == 1 and sum("Copy_20261024-100001" in n for n in names) == 1, listed


def test_index_writes_are_safe():
    """A writer never saves a list it read earlier, never overwrites a file it can't read, and drops nothing it
    doesn't know; a killed writer's temp file and a made-but-unregistered folder are healed."""
    path = config.config_dir() / index.INDEX
    x, y = make("X_20261024-100000"), make("Y_20261024-100001")
    stale = config.config_dir() / "migrations-tmp-x.json"
    stale.write_text("{")
    path.write_text(json.dumps({"format": 1, "future": "kept", "migrations": []}))
    assert {e.folder for e in index.entries(save=False)} == {x.folder, y.folder}  # the scan finds both
    subprocess.run([sys.executable, "-c", "import sys; from pathlib import Path; from harmonify.migration import "
                    "index, layout; index.add(*layout.open(Path(sys.argv[1])))", str(x.folder)], check=True)
    index.add(*layout.open(y.folder))  # after the other process's add: re-read under the lock, X stays
    data = json.loads(path.read_text())
    assert {e["folder"] for e in data["migrations"]} == {str(x.folder), str(y.folder)}
    assert data["future"] == "kept" and not stale.exists()

    for broken in ("{", json.dumps({"migrations": [{"folder": "relative"}]})):
        path.write_text(broken)
        with pytest.raises(config.ConfigError) as e:
            index.add(*layout.open(x.folder))
        assert e.value.key == "index.unreadable" and path.read_text() == broken
        assert index.running() is None  # readers never fail on it


def test_shared_lock_and_refusals(tmp_path, monkeypatch, capsys):
    """One tool-using command at a time, refused by name; config's refusal names the migration outside config.lock;
    a duplicate is never continued."""
    tools, java = tmp_path / "tools", paths.java(tmp_path / "jdk")  # bin/java, on Windows bin/java.exe
    (tools / "sdk/default").mkdir(parents=True)
    java.parent.mkdir(parents=True)
    java.write_text("")
    java.chmod(0o755)
    x = make("X_20261024-100000")
    c = hold(x.folder, "shared", "run")
    try:
        with pytest.raises(config.ConfigError) as e:
            with index.shared("create Y"):
                pass
        assert (e.value.key, e.value.params) == ("lock.migration_running", {"name": x.name})
        cfg_lock = config.config_path() / "locks/config.lock"
        seen = []
        running = index.running

        def checked():
            seen.append(locks.held(cfg_lock))  # config.lock is free while the index is read
            return running()

        monkeypatch.setattr(index, "running", checked)
        for key, value in (("harmonyos_tools_dir", tools), ("java_home", java.parents[1])):
            with pytest.raises(config.ConfigError) as e:
                config.set_value(key, str(value))
            assert (e.value.key, e.value.params) == ("config.running", {"name": x.name})
        assert seen == [None, None]
        assert config.set_value("language", "zh") == "zh"
    finally:
        end(c)
    c = hold(x.folder, "shared")  # the shared lock only: another command, named by its holder line
    try:
        with pytest.raises(config.ConfigError) as e:
            with index.shared("create Y"):
                pass
        assert e.value.key == "lock.busy" and f"migrate {x.name}" in e.value.params["holder"]
        with pytest.raises(config.ConfigError) as e:
            config.reset("harmonyos_tools_dir")
        assert e.value.key == "config.busy" and f"pid {c.holder}" in e.value.params["holder"]
    finally:
        end(c)

    copy = Migration(config.migrations_dir() / "X_20261024-100001")
    shutil.copytree(x.folder, copy.folder, symlinks=True)
    assert install.run([copy.name]) == 1  # a copied migration folder is never installed: neither copy is
    assert capsys.readouterr().err.strip() == t("hint.duplicate", name=copy.name, path=copy.folder,
                                                other=x.folder) + "\n  " + t("hint.remove_one")
    for m in (x, copy):
        assert not os.path.lexists(m.records / records.RECORDS) and locks.held(m.run_lock) is None
    assert locks.held(config.config_path() / "locks" / config.SHARED_LOCK) is None


@pytest.mark.windows
@pytest.mark.symlinks
def test_a_typed_link_windows_cant_follow_names_no_migration(tmp_path):
    """A typed path through a link Windows can't follow (WinError 4392) names no migration, never a traceback."""
    from harmonify.cli import migrate, migrations

    link = tmp_path / "past"
    os.symlink(os.path.join(*[os.pardir] * (len(tmp_path.parts) + 3), *tmp_path.parts[1:]), link, True)
    make("Cool_20261025-100000")
    for arg, key in ((str(link), "migrate.unknown"), (str(link / "Cool_20261025-100000"), "migrate.no_path")):
        assert index.find(arg) == []
        with pytest.raises(config.ConfigError) as e:
            migrate._by_name(arg, None, False)
        assert e.value.key == key
        with pytest.raises(config.ConfigError) as e:
            migrations.pick(arg)
        assert e.value.key == "status.unknown"


def test_a_migration_folder_renamed_with_a_rule_character_is_not_opened(capsys):
    """Claude Code's rules name the migration's folders: [1] in its name or a folder above would also match a
    look-alike's. ( ) stay literal."""
    from harmonify.cli import migrate, migrations

    config.config_dir()
    m = make("Cool_20261024-100000")
    bad = m.folder.rename(m.folder.with_name("Cool[1]_20261024-100000"))
    with pytest.raises(config.ConfigError) as e:
        layout.open(bad)
    assert e.value.key == "layout.bad_name"
    ok = bad.rename(bad.with_name("Cool (1)_20261024-100000"))
    assert layout.open(ok)[0].name == ok.name
    (moved := ok.parent / "old[1]").mkdir()  # moved by hand under such a folder, continued by its path
    with pytest.raises(config.ConfigError) as e:
        layout.open(ok := ok.rename(moved / ok.name))
    assert e.value.key == "layout.bad_name"
    entry, = index.find(str(ok))  # as `status <path>` adds it: then refused by name too, before consent or a question
    assert migrate._continue(index.find(entry.name)[0]) == 1 and "Rename that folder" in capsys.readouterr().err
    layout.write_record(Migration(ok), index._record(ok) | {"run": {"ai": "gpt"}})
    records.append(Migration(ok), "run-start", sync=True)
    records.append(Migration(ok), "run-end", sync=True, reason="logged-out")  # its AI can't be read through open
    v, = [v for v in index.views() if v.entry.folder == ok]
    status = "\n".join(migrations.detail(v))
    assert migrations.continue_command(ok) not in status and "claude" not in status.lower() and "Rename that folder" in status


def test_a_migration_folder_named_with_a_control_character_is_listed_but_not_run(tmp_path, capsys, monkeypatch):
    """A folder renamed with a control or format character stays listed, name escaped; continuing it says to rename it.

    Windows refuses ESC in a name, but not U+202E."""
    from harmonify import terminal
    from harmonify.cli import migrate, migrations

    config.config_dir()
    control = "\u202e" if sys.platform == "win32" else "\x1b"
    good = make("Cool_20261024-100000")
    assert [e.folder for e in index.entries()] == [good.folder]
    bad = good.folder.with_name(f"Cool{control}[2J_20261024-100000")
    good.folder.rename(bad)
    v, = index.views()
    rename = str(t("layout.bad_name", path=bad))
    assert (v.entry.folder, v.state) == (bad, "stopped") and control not in rename
    listed = migrations.listing([v])  # its row says what to do; why and where come once, without the name again
    assert str(migrations.hint(v)) == rename and control not in "\n".join(listed)
    assert [str(t("state.rename")) in row for row in listed if printable(bad.name) in row] == [True]
    assert "! " + str(t("list.rename_one", where=bad.parent)).split("\n")[0] in listed
    layout.write_record(Migration(bad), index._record(bad) | {"android_build": {"outcome": "source-only", "why": "access"},
                                                              "project": "/gone/Cool.zip"})
    status = "\n".join(migrations.detail(v))  # says to rename it, and offers no continue command that would refuse
    assert rename in status and migrations.continue_command(bad) not in status and control not in status
    bare = "\n".join(migrations.unfinished())  # bare harmonify's block: the same, in its row
    assert "  " + str(t("bare.rename", name=bad.name)) in bare and migrations.continue_command(bad) not in bare
    assert migrate._continue(v.entry) == 1 and rename in capsys.readouterr().err  # before consent or a question
    assert install._entry(str(bad)) == 1 and rename in capsys.readouterr().err  # not "continue it with: migrate ..."
    with pytest.raises(config.ConfigError) as e:  # a folder inside it: not "or continue it: harmonify migrate ..."
        migrate._new(bad / "harmonify-data", None, bad.parent, False)
    assert e.value.key == "layout.bad_name"
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: False)  # its zip, downloaded again and not unpacked
    assert migrate._zip(tmp_path / "Cool.zip", None, bad.parent, False) == 1
    assert bad.name.split(control)[0] not in capsys.readouterr().out  # no "Or continue: harmonify migrate <it>"
    for record in ({"type": "run-start"}, {"type": "run-end", "reason": "final-build-failed"}):
        records.append(Migration(bad), record.pop("type"), sync=True, **record)
    assert migrate._continue(v.entry) == 1 and rename in capsys.readouterr().err  # finished: no install command either
    assert str(migrate.build_failed_next(Migration(bad))) not in "\n".join(migrations.detail(index.view(v.entry)))
    with pytest.raises(config.ConfigError) as e:
        layout.open(bad)
    assert e.value.key == "layout.bad_name"
    rebuild = subprocess.run([sys.executable, "-I", "-m", "harmonify.report", str(bad)], capture_output=True, text=True,
                             encoding="utf-8")
    assert rebuild.returncode == 1 and bad.name not in rebuild.stderr and printable(bad.name) in rebuild.stderr
    copy = Path(shutil.copytree(bad, bad.with_name(bad.name[:-1] + "1")))  # one of two copies, then gone: each has its
    assert migrations.rename_note(index.views()) == []  # own line, and renaming it would not help
    shutil.rmtree(copy)
    assert [e.folder for e in index.entries()] == [bad]
    away = bad.rename(tmp_path / "away")
    v, = index.views()
    assert v.state == "missing" and migrations.rename_note([v]) == []
    assert str(t("state.rename")) not in migrations.mark(v, needs=True)[0]
    away.rename(good.folder)
    v, = index.views()
    assert v.entry.folder == good.folder and migrations.hint(v) is None and layout.open(good.folder)[0].folder == good.folder
    with pytest.raises(config.ConfigError) as e:  # renamed back: "or continue it" names it
        migrate._new(good.folder / "harmonify-data", None, good.folder.parent, False)
    assert e.value.key == "migrate.inside_migration"
    assert e.value.params == {"path": good.folder / "harmonify-data", "name": good.name}
    records.append(good, "run-start", sync=True)  # continued again, killed: unfinished, its zip downloaded again
    assert migrate._zip(tmp_path / "Cool.zip", None, good.folder.parent, False) == 1
    assert f"Or continue: harmonify migrate {good.name}" in capsys.readouterr().out
    project = tmp_path / f"Cool{control}x"  # a project folder, not a migration: never refused for its name
    project.mkdir()
    with pytest.raises(config.ConfigError) as e:
        layout.open(project)
    assert e.value.key == "layout.not_migration"
