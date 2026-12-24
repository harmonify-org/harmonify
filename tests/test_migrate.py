import contextlib
import errno
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from harmonify.ai.claude_code import ClaudeCode
from harmonify import cli, config, consent, doctor, setup, signing, terminal
from harmonify.agent.hmfy import locks
from harmonify.android.project import Variant
from harmonify.cli import install as install_cli
from harmonify.cli import migrate as migrate_cli
from harmonify.cli import migrations, start
from harmonify.messages import Own, t
from harmonify.migration import agent_loop, features, finish, index, layout, pause, records, scaffold, source_platform
from harmonify.system import disk, host
from harmonify.terminal import screen

from conftest import denied, git_bash, pasted
from test_index import make
from test_records import mig
from test_terminal import on_screen, plain
from test_ios_given import archived, ios_app
from test_ios_given import zipped as zipped_app
from test_wiring import tools_config


def project(root, app_id="com.example.cool", flavors=""):
    files = {"settings.gradle": "include ':app'\n",
             "app/build.gradle": "apply plugin: 'com.android.application'\n"
                                 f"android {{ defaultConfig {{ applicationId '{app_id}' }}\n{flavors} }}\n",
             "app/src/main/AndroidManifest.xml": '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
                                                 '<application android:label="Cool Mall"/></manifest>',
             "app/src/main/java/Main.kt": "class Main"}
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def zipped(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path


def tree(root):
    """Every entry under `root`, hidden ones included."""
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


class Harness:
    """`harmonify migrate` in this process: a terminal, doctor and signing faked, the run recorded, not started."""

    def __init__(self, tmp_path, monkeypatch, capsys):
        tools_config(tmp_path, migrations_dir=str(tmp_path / "w"), android_device="emulator")  # no phone matched
        # Windows keeps its migrations in the root's Projects folder whatever the setting
        self.top, self.capsys, self.runs, self.asked, self.builds = config.migrations_path(), capsys, [], [], []
        self.answer, self.failures, self.warned, self.sorts, self.sorted = False, [], [], {}, []
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(terminal, "is_interactive", lambda: True)
        # None: unanswered, the question's default
        monkeypatch.setattr(terminal, "confirm", lambda q, **k: self.asked.append(q) or self.warned.extend(
            k.get("warn", ())) or (k["default"] if self.answer is None else self.answer))
        monkeypatch.setattr(terminal, "menu", lambda title, options, **k: self.asked.append(title) or k["default"])
        monkeypatch.setattr(doctor, "start_checks", lambda *a: self.failures)
        monkeypatch.setattr(disk, "low", lambda paths: [])  # the copy-space tests fake a small disk past step 7
        monkeypatch.setattr(migrate_cli, "_android_tools", lambda kind, also: None)  # step 6b: test_android_sdk
        monkeypatch.setattr(start, "ask_account", lambda provider: ("none", []))  # test_secrets asks it
        monkeypatch.setattr(signing, "sweep_leftovers", lambda: None)
        monkeypatch.setattr(signing, "sweep_retired", lambda: None)
        monkeypatch.setattr(signing, "choose", lambda run, udids: signing.Choice("0" * 16, "1" * 16, "com.x"))
        signer = type("S", (), {"profile": None, "key_pwd": "fake-key-1", "keystore_pwd": "fake-store-1"})()
        monkeypatch.setattr(signing, "ready", lambda run: signing.Ready(signing.choose(run, ()), signer, None))
        monkeypatch.setattr(agent_loop, "run", self.run)
        monkeypatch.setattr(migrate_cli, "_resort", self.resort)  # never a real AI session
        # a Mac set up for both kinds of app, on any OS: a test about the Your apps pick sets its own
        monkeypatch.setattr(config, "source_apps", lambda: "both")
        monkeypatch.setattr(ClaudeCode, "version", lambda self: "2.1.319")  # never the real claude
        monkeypatch.setenv("HARMONIFY_SERIAL", "standin-hm")  # a fixed phone: never matched, no hdc
        monkeypatch.setattr(screen, "Live", lambda *a, **k: contextlib.nullcontext())  # no terminal here
        for provider in consent.VERSIONS:  # agreed already (test_consent asks them)
            consent.record(provider, "consent")
            consent.record(provider, "ack")

    def run(self, m, record, signer, bundle, prepare=None, state=None, **kw):  # the run's first step, no sessions
        if prepare is not None:
            state.notices += prepare()
        print(*state.notices, sep="\n")  # the live screen's `!` lines, which this run has no screen for
        self.runs.append((m, record))
        self.builds.append("android_build" in state.steps)  # the build row: step 3 runs
        return "cap", ""

    def resort(self, m, b, run, account, signer):  # a fix's re-sort: each reason in `sorts` gets its category
        from harmonify.migration import resort

        if not resort.unsorted(features.load(m.data)):  # as the real one: sorted already (before the list), nothing
            return
        self.sorted.append(m)
        self.sorted_on = [*getattr(self, "sorted_on", []), b.name]  # the AI it ran on
        with features.edit(m.data) as d:
            for r in d["rows"]:
                if r["state"] == "blocked" and (new := self.sorts.get(r["reason"])):
                    r["reason"] = new

    def __call__(self, *args, command="migrate"):
        try:
            code = cli.main([command, *map(str, args)])
        except SystemExit as e:
            code = e.code
        out, err = self.capsys.readouterr()
        return code, out + err

    def chat(self, *args):
        return self(*args, command="chat")

    def fix(self, *args):
        """`harmonify chat`, the customer asking on its list for everything still open to be worked on (Ctrl+F)."""
        from harmonify.cli import issues_screen
        from harmonify.migration.activity import State

        def all_open(m, app, **k):
            view = issues_screen.View(m, State(m, app))
            view.auto = True
            return view

        with self.monkeypatch.context() as now:
            now.setattr(issues_screen, "browse", all_open)
            return self.chat(*args)


def test_an_elevated_migration_stops_before_creating_anything(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(host, "elevated", lambda: True)
    code, out = migrate(project(tmp_path / "Cool"))
    assert code == 1 and t("elevated.windows" if sys.platform == "win32" else "elevated.linux") in out
    assert not migrate.runs and tree(migrate.top) == [] and not index.entries()


def test_unpack(tmp_path, monkeypatch, capsys):
    """A zip is unpacked inside the migration, never beside it or twice, and a killed unpack's leftovers are swept."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    evil = zipped(tmp_path / "evil.zip", {"p/settings.gradle": "", "../x": "x"})
    code, out = migrate(evil)
    assert code == 1 and "can't be unpacked safely" in out
    assert tree(migrate.top) == [] and not (tmp_path / "x").exists()

    proj = project(tmp_path / "src/CoolMall-main")
    files = {f"CoolMall-main/{p.relative_to(proj)}": p.read_text() for p in proj.rglob("*") if p.is_file()}
    files |= {"CoolMall-main/.git/HEAD": "ref", "CoolMall-main/app/build/outputs/a.apk": "x", "README.md": "beside"}
    cool = zipped(tmp_path / "CoolMall-main.zip", files)
    before, beside = cool.read_bytes(), sorted(os.listdir(tmp_path))
    copytree = shutil.copytree

    def only_the_template(src, *a, **k):  # the unpacked project is renamed to original/; only source/ is copied
        assert "templates" in Path(src).parts or "/harmonify-data/original" in Path(src).as_posix(), src
        return copytree(src, *a, **k)

    monkeypatch.setattr(shutil, "copytree", only_the_template)
    code, out = migrate(cool)
    assert code == 0 and "Original app            Built from your project" in plain(out), out  # no --apk: built
    [(m, record)] = migrate.runs
    assert sorted(os.listdir(m.work / "source")) == ["app", "settings.gradle"]  # no .git, no README beside it
    assert not (m.work / "source/app/build").exists() and record["project"] == str(cool)
    assert cool.read_bytes() == before and sorted(os.listdir(tmp_path)) == beside  # nothing beside the zip
    assert [p.name for p in migrate.top.iterdir()] == [m.name] and m.name.startswith("CoolMall_")

    migrate.asked.clear()
    code, out = migrate(cool, "--continue")  # the zip this migration came from: read without a question, unchanged: continued
    assert migrate.asked == [] and "Reading CoolMall-main.zip to check for changes" in out
    assert code == 0 and f"Continuing {m.name}…" in out and migrate.runs[1][0] == m
    assert [p.name for p in migrate.top.iterdir()] == [m.name]  # the fresh unpack is gone
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="done", n=1)
    code, out = migrate(cool, "--continue")  # finished: nothing to continue, nothing made
    shown = f'"{cool}"' if os.name == "nt" else shlex.quote(str(cool))  # every Windows path quoted
    assert code == 1 and t("rules.nothing_to_continue", project=shown) in out, out
    assert [p.name for p in migrate.top.iterdir()] == [m.name]
    migrate.asked.clear()
    migrate.answer = True
    code, out = migrate(cool)  # finished and unchanged: a new one, never "Start a new migration?"
    assert code == 0 and len(migrate.runs) == 3 and migrate.runs[2][0] != m
    assert not any("finished migration of this app" in q or "Start a new migration" in q for q in migrate.asked)
    scaffold.remove(migrate.runs[2][0].folder)

    other = zipped(tmp_path / "Other.zip", {k.replace("CoolMall-main", "Other"): v.replace("com.example.cool", "o.x")
                                            for k, v in files.items()})
    extract, calls = zipfile.ZipFile.extract, []

    def interrupted(self, member, path=None, pwd=None):
        calls.append(member)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return extract(self, member, path, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "extract", interrupted)
    assert migrate(other)[0] == 130
    assert [p.name for p in migrate.top.iterdir()] == [m.name]
    monkeypatch.setattr(zipfile.ZipFile, "extract", extract)

    killed = scaffold.new_setup(migrate.top, "Cool Mall (2)")  # what a SIGKILL leaves, odd name and all
    assert scaffold.SETUP.fullmatch(killed.name)
    (killed / "harmonify-data/zip").mkdir(parents=True)
    (killed / "harmonify-data/setup.lock").write_text("")  # its lock file, no longer held
    (killed / "harmonify-data/zip/big").write_bytes(b"x")  # counted as 3 GB below: NTFS writes a real one out in full
    real = shutil.disk_usage

    def usage(path):  # 4 GB disk: the leftover's 3 GB would leave too little for the zip plus the 1 GB spare
        used = sum(p.stat().st_size for p in migrate.top.rglob("*") if p.is_file())
        used += 3 * 10**9 if killed.exists() else 0
        return real(path)._replace(free=4 * 10**9 - used)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    code, out = migrate(other)
    assert code == 0, out
    assert sorted(p.name for p in migrate.top.iterdir()) == sorted([m.name, migrate.runs[-1][0].name])


@pytest.mark.windows
def test_windows_path_traps(tmp_path, monkeypatch, capsys):
    """Zips Windows can't unpack exactly are refused first; a junction in a project is copied without its target."""
    import _winapi

    from harmonify.android import project as android
    from harmonify.migration import rules

    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    base = {"P/settings.gradle": "include ':app'\n", "P/app/build.gradle": "apply plugin: 'com.android.application'\n"}
    for name, extra, key in (("aux.zip", {"P/app/src/aux.kt": ""}, "Windows can't store P/app/src/aux.kt"),
                             ("twins.zip", {"P/app/A.kt": "1", "P/app/a.kt": "2"}, "differ only in upper and lower")):
        code, out = migrate(zipped(tmp_path / name, base | extra))
        assert code == 1 and key in out and tree(migrate.top) == [], out

    proj = project(tmp_path / "Cool")
    _winapi.CreateJunction("C:\\", str(proj / "app/drive"))
    code, out = migrate(proj)
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert not os.path.lexists(m.original / "app/drive") and not os.path.lexists(m.work / "source/app/drive")
    copied = json.loads((m.records / rules.SOURCE_FILES).read_text(encoding="utf-8"))
    assert rules.changed_files(copied, android.fingerprint(proj)[1]) == []
    code, out = migrate(proj, "--continue")
    assert code == 0 and f"Continuing {m.name}" in out, out


def test_nothing_made_on_a_blocking_failure(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.failures = [doctor.Line("fail", "No password store", "Install one.")]
    code, out = migrate(project(tmp_path / "Cool"))
    assert code == 1 and "✗" in out and "No password store.\n      Install one." in out and "1 problems above" in out
    assert migrate.runs == []
    assert tree(migrate.top) == [] and index.entries() == []
    assert locks.held(config.config_path() / "locks" / config.SHARED_LOCK) is None


def test_identity(tmp_path, monkeypatch, capsys):
    a, b = Path("/x/A"), Path("/x/B")
    unknown = Variant(":app", "debug", None, "")
    entry = index.Entry("id", Path("/m/A_20261024-100000"), "A", "", project=str(a), module=":app", variant="debug")
    assert index.same_app(entry, a, unknown) and not index.same_app(entry, b, unknown)

    migrate = Harness(tmp_path, monkeypatch, capsys)
    flavors = "productFlavors { free { applicationIdSuffix '.free' }\npaid { } }"
    root = project(tmp_path / "Cool", flavors=flavors)
    old = make("Cool_20261024-090000", created="2026-10-24T09:00:00Z")
    layout.write_record(old, json.loads(old.record_file.read_text()) | {
        "project": str(root), "app_id": "com.example.cool", "module": ":app", "variant": "paidDebug"})
    records.append(old, "run-start", sync=True)
    records.append(old, "run-end", sync=True, reason="cap", n=1)
    (root / "app/src/main/java/Main.kt").write_text("class Main { }")  # the project changed since
    code, out = migrate(root, "--continue")
    assert code == 0 and "Which app should harmonify migrate?" in migrate.asked
    assert migrate.runs[-1][0] == old  # the default led to it (asked: made before fingerprints), not to a new one
    assert any("harmonify can't tell what changed since" in q for q in migrate.asked)

    if sys.platform == "darwin":  # APFS takes only UTF-8 names
        return
    odd = old.folder.parent / "Cool\udcff_20261024-090000"  # byte 0xff on POSIX; a lone surrogate on Windows
    old.folder.rename(odd)
    code, out = migrate(odd.name)  # as Python's argv carries it
    assert code == 0 and migrate.runs[-1][0].folder == odd
    if os.name == "nt":  # real cmd.exe and PowerShell read each printed name back (bash's $'...' form: below)
        common = [f"{app}_20261024-090000" for app in ("Cool App", "Bob's App", "Amp&Co", "a^b", "(x)", "a;b", "a,b")]
        # PowerShell expands $ and a backtick in double quotes and ends them at a typographic quote; cmd.exe expands
        # %NAME% in any quotes
        rare = [f"{app}_20261024-090000" for app in ("Dollar$x", "Tick`x", "Quote“x”", "Low„x", "Pct%PATH%")]
        # no shell found (Explorer, an editor, a launcher harmonify doesn't know): one form every shell reads, else
        # single quotes, which PowerShell and Git Bash read
        for typed, names, shells in (("cmd", common + rare[:-1], ("cmd",)), ("powershell", common + rare, ("powershell",)),
                                     ("posix", common + rare, ("bash",)), ("", common, ("cmd", "powershell", "bash")),
                                     ("", common + rare, ("powershell", "bash"))):
            shells = tuple(s for s in shells if s != "bash" or git_bash())
            monkeypatch.setattr(host, "windows_shell", lambda typed=typed: typed)
            words = " ".join(migrations.continue_command(odd.parent / n).removeprefix("harmonify migrate ") for n in names)
            assert pasted(words, tmp_path, shells) == dict.fromkeys(shells, names), (typed, words)
        # a run's end in the report, read later in any shell: one command all of them read, else one for each, read
        # back by the shell it names (Pct%PATH%: cmd.exe expands it in any quotes, as above; It's $5: no two alike)
        named, lines = {"powershell": "powershell", "cmd": "cmd", "posix": "bash"}, {}
        names = common + rare[:-1] + ["It's $5_20261024-090000"]
        for n in names:
            forms = migrations.continue_anywhere(odd.parent / n)
            assert set(forms) == {"command"} or set(forms) == set(named) and len(set(forms.values())) > 1, forms
            for shell, command in forms.items():
                assert command.startswith("harmonify migrate "), forms
                for s in named.values() if shell == "command" else (named[shell],):
                    lines.setdefault(s, []).append(command.removeprefix("harmonify migrate "))
        for shell in (s for s in lines if s != "bash" or git_bash()):
            assert pasted(" ".join(lines[shell]), tmp_path, (shell,))[shell] == names, lines[shell]
        return
    command = migrations.continue_command(odd)
    assert command.startswith("harmonify migrate $'")
    printed = subprocess.run(["bash", "-c", f"printf %s {command.removeprefix('harmonify migrate ')}"],
                             capture_output=True, check=True).stdout
    assert printed == os.fsencode(odd)



def test_copy_failures_and_live_setups(tmp_path, monkeypatch, capsys):
    """A copy that can't finish says why and leaves nothing; another settings folder's live setup is never swept."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    (tmp_path / "Downloads").mkdir()
    project(tmp_path / "Downloads/OldApp")
    tarball = tmp_path / "Downloads/Notes.tar.gz"
    tarball.write_bytes(b"x")
    code, out = migrate(tarball)
    assert code == 1 and f"No migration named {tarball}" in out and migrate.runs == []
    code, out = migrate(tmp_path / "Downloads/Notes")  # a mistyped path, not a name
    assert code == 1 and f"harmonify: {tmp_path / 'Downloads/Notes'} doesn't exist. Check the path" in out

    root = project(tmp_path / "Cool")
    if hasattr(os, "mkfifo"):  # POSIX: Windows has no named pipe in a folder
        os.mkfifo(root / "app/pipe")  # skipped, never a hang
    secret = root / "app/src/main/java/Secret.kt"
    secret.write_text("x")
    with denied(secret, 0, "RD"):
        code, out = migrate(root)
    assert code == 1 and f"harmonify can't copy your project: it can't read {secret}" in out and "Traceback" not in out
    assert tree(migrate.top) == [] and index.entries() == []

    real = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda p: real(p)._replace(free=scaffold.SPARE + 10))
    code, out = migrate(root)
    assert code == 1 and "it needs about 1.1 GB, and 1.0 GB is free" in out and tree(migrate.top) == []  # the spare counts in "needs"
    monkeypatch.setattr(shutil, "disk_usage", real)
    makedirs, copy2 = os.makedirs, shutil.copy2

    def quota(name, *a, **k):  # a sub-folder's own failure, which copytree only gathers as text
        if Path(name).as_posix().endswith("original/app"):
            raise OSError(errno.EDQUOT, os.strerror(errno.EDQUOT), str(name))
        return makedirs(name, *a, **k)

    def full(src, dst, **k):  # the destination's write
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), dst)

    for module, name, fake, real_ in ((os, "makedirs", quota, makedirs), (shutil, "copy2", full, copy2)):
        monkeypatch.setattr(module, name, fake)
        code, out = migrate(root)
        assert code == 1 and "There isn't enough free space in" in out and tree(migrate.top) == [], name
        monkeypatch.setattr(module, name, real_)

    def broken(src, dst, **k):  # harmonify's own side, not about space
        raise OSError(errno.EIO, os.strerror(errno.EIO), dst)

    monkeypatch.setattr(shutil, "copy2", broken)
    code, out = migrate(root)
    assert code == 1 and f"harmonify can't write to {migrate.top}" in out and tree(migrate.top) == []
    monkeypatch.setattr(shutil, "copy2", copy2)

    live = scaffold.new_setup(migrate.top, "Swept")
    lock = locks.lock

    @contextlib.contextmanager
    def swept(path, *a, **k):  # a sweep deletes the folder between the lock file's open and its flock
        with lock(path, *a, **k) as fd:
            scaffold.remove(live)
            yield fd

    monkeypatch.setattr(locks, "lock", swept)
    with pytest.raises(SystemExit, match="no free folder name for Swept_"), scaffold.setup_lock(live):
        pass
    monkeypatch.setattr(locks, "lock", lock)

    live = scaffold.new_setup(migrate.top, "Other")  # another settings folder's migrate, mid-setup
    (live / "harmonify-data").mkdir()
    with scaffold.setup_lock(live):
        code, out = migrate(root)
        assert code == 0, out
        assert live.exists()
    [(m, _)] = migrate.runs
    assert not os.path.lexists(m.work / "source/app/pipe") and not os.path.lexists(m.data / scaffold.SETUP_LOCK)
    os.utime(live, (0, 0))  # its migrate is gone and the lock released: the next sweep takes it
    code, out = migrate(root, "--continue")
    assert f"Continuing {m.name}…" in out and not live.exists()

    if os.name == "nt":  # last, so an elevated run still makes every check above
        from harmonify.system import win32

        if win32.elevated():
            pytest.skip("an administrator process can write to a folder despite a deny entry, and harmonify "
                        "refuses to run in one")
    with denied(migrate.top, 0o500, "W"):  # a read-only migrations folder
        code, out = migrate(root)
    assert code == 1 and f"harmonify can't write to {migrate.top}" in out and "Traceback" not in out


def run_install_step(monkeypatch, m, facts=None):
    """agent_loop._run with fakes, for a stand-in `src-install` (m's standin-install.py) that prints `Failure [<code>]`
    and counts its calls; `facts` stand in for the phone's. Returns the screen's notices."""
    class Run:
        def __init__(self, work): pass
        def open(self): pass
        def start(self, name, argv, **popen):
            assert name == "install" and "src-install" in argv  # in a unit of the run
            return subprocess.Popen([sys.executable, str(m.folder / "standin-install.py"),
                                     *argv[argv.index("src-install"):]], **popen)
        def stop(self, name, grace): pass
        def running(self, name): return False
        def close(self): pass

    class Relay:
        def __init__(self, *a, **k): pass
        def start(self): return 1
        token, signing_problem, mailbox, stopping = "t", None, None, None
        def open_hm_build(self, build): pass
        def refuse(self): pass
        def wait(self): pass

    def loop(run, m, model, agent, serial, current, source, state=None, *rest):
        n = records.last_round(m) + 1
        (m.sessions / f"{n}.jsonl").write_text("")
        agent_loop._end_session(run, m, n, time.time(), 0)
        return "cap", ""

    for name, fake in (("Run", Run), ("Relay", Relay), ("_session_loop", loop), ("hm_serial", lambda *a: "x"),
                       ("hm_lock", lambda *a: "x"), ("start_servers", lambda *a, **k: None),
                       ("_before_session", lambda *a, **k: None), ("write_agent_files", lambda *a, **k: {}),
                       ("_write_report", lambda m, state: None)):
        monkeypatch.setattr(agent_loop, name, fake)
    if facts:
        monkeypatch.setattr(agent_loop.matching, "facts", lambda serial: facts)
    state = agent_loop.State(layout.Migration(m.folder))
    agent_loop._run(state.m, "m", None, "b", "standin-android", state)
    return "\n".join(state.notices)


def test_the_install_never_traps(tmp_path, monkeypatch):
    """A failed original install is said and recorded and the run goes on source-only; only device-side causes retry."""
    def migration(name, code):
        m = mig(tmp_path / name)
        layout.write_record(m, {"format": 1, "id": name, "app": name, "app_id": "com.x", "project": "/p"})
        (m.records / "original-app.apk").write_bytes(b"apk")
        (m.records / "original-app-tmp-1.apk").write_bytes(b"a killed save's copy")
        (m.folder / "standin-install.py").write_text(
            f"import sys\nwith open({str(m.folder / 'tries')!r}, 'a') as f: f.write('x')\n"
            f"print('adb: failed to install ' + sys.argv[2] + ': Failure [{code}]')\n", encoding="utf-8")
        return m

    def start(m):
        return run_install_step(monkeypatch, m)

    abi = migration("abi", "INSTALL_FAILED_NO_MATCHING_ABIS: no native code")
    out = start(abi)
    assert "couldn't be installed on the Android phone standin-android" in out and "won't try it again" in out
    got = records.read(abi)
    assert [r["type"] for r in got] == ["run-start", "original-app", "round", "run-end"]
    assert got[1]["installed"] is False and got[1]["why"] == "abi"
    assert layout.open(abi.folder)[1]["source_apk_failed"] == "abi"
    assert not list(abi.records.glob("original-app-tmp-*"))  # swept at the start
    start(abi)
    assert (abi.folder / "tries").read_text().count("x") == 1  # not tried again

    storage = migration("storage", "INSTALL_FAILED_INSUFFICIENT_STORAGE")
    assert "tries again at the next start" in start(storage)
    start(storage)
    assert (storage.folder / "tries").read_text().count("x") == 2
    assert "source_apk_failed" not in layout.open(storage.folder)[1]


def test_a_device_that_lacks_what_the_app_needs_gets_no_install(tmp_path, monkeypatch):
    """A device below the APK's API gets no install, and the reason is recorded as an APK-side cause."""
    m = mig(tmp_path / "needs")
    layout.write_record(m, {"format": 1, "id": "needs", "app": "needs", "app_id": "com.x", "project": "/p"})
    (m.records / "original-app.apk").write_bytes((Path(__file__).parent / "fixtures/needs.apk").read_bytes())
    (m.folder / "standin-install.py").write_text(
        f"with open({str(m.folder / 'tries')!r}, 'a') as f: f.write('x')\nprint('Success')\n", encoding="utf-8")
    facts = agent_loop.matching.Facts(29, ("arm64-v8a", "armeabi-v7a"), frozenset({"android.hardware.nfc"}), True)
    out = run_install_step(monkeypatch, m, facts)
    assert "it needs Android API 30 or newer (it has API 29), which this device doesn't have" in out
    assert not (m.folder / "tries").exists()
    got = [x for x in records.read(m) if x["type"] == "original-app"]
    assert got[0]["installed"] is False and got[0]["why"] == "needs"
    assert layout.open(m.folder)[1]["source_apk_failed"] == "needs"


def test_an_app_that_only_lacks_a_feature_or_the_play_store_is_installed(tmp_path, monkeypatch):
    """An app that only lacks a feature or the Play Store still installs on harmonify's emulator."""
    m = mig(tmp_path / "store")
    layout.write_record(m, {"format": 1, "id": "store", "app": "store", "app_id": "com.x", "project": "/p"})
    (m.records / "original-app.apk").write_bytes((Path(__file__).parent / "fixtures/needs.apk").read_bytes())
    (m.folder / "standin-install.py").write_text(
        f"with open({str(m.folder / 'tries')!r}, 'a') as f: f.write('x')\nprint('Success')\n", encoding="utf-8")
    facts = agent_loop.matching.Facts(36, ("arm64-v8a", "armeabi-v7a"), frozenset({"android.hardware.camera"}), False)
    run_install_step(monkeypatch, m, facts)
    assert (m.folder / "tries").read_text() == "x"
    assert "source_apk_failed" not in layout.open(m.folder)[1]


def test_a_split_set_installs_as_one_app_where_its_native_code_runs(tmp_path, monkeypatch):
    """A saved split set goes to the install with its parts; a device without a processor for the native code its
    parts carry gets no install."""
    fixtures = Path(__file__).parent / "fixtures"

    def installed(name, abis):
        m = mig(tmp_path / name)
        layout.write_record(m, {"format": 6, "id": name, "app": name, "app_id": "org.harmonify.fixture", "project": "/p"})
        (m.records / "original-app.apk").write_bytes((fixtures / "minimal.apk").read_bytes())
        (m.records / "original-app-parts").mkdir()
        (m.records / "original-app-parts/0.apk").write_bytes((fixtures / "split.apk").read_bytes())
        (m.folder / "standin-install.py").write_text(
            f"import sys\nopen({str(m.folder / 'args')!r}, 'w').write(' '.join(sys.argv[2:]))\nprint('Success')\n",
            encoding="utf-8")
        out = run_install_step(monkeypatch, m, agent_loop.matching.Facts(36, abis, frozenset(), True))
        return m, out, (m.folder / "args").read_text() if (m.folder / "args").exists() else None

    m, out, args = installed("arm", ("arm64-v8a", "armeabi-v7a"))
    assert args == f"{m.records / 'original-app.apk'} --parts={m.records / 'original-app-parts'}", out
    m, out, args = installed("x86", ("x86_64",))
    assert args is None and "a processor for its native code (arm64-v8a; it runs x86_64)" in out, out


def test_an_intel_only_ending_reopens_once_rosetta_is_installed(tmp_path, monkeypatch, capsys):
    """An Intel-only build ending reopens only once this Mac can run it."""
    from harmonify.system import host

    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    code, out = migrate(project(tmp_path / "Cool"))
    [(m, _)] = migrate.runs
    intel = {"outcome": "source-only", "why": "intel_macos", "tool": "aapt2"}
    layout.write_record(m, layout.open(m.folder)[1] | {"android_build": intel})
    rosetta = [False]
    monkeypatch.setattr(host, "rosetta", lambda: rosetta[0])
    code, out = migrate(m.name)
    assert code == 0 and migrate.builds[-1] is False and layout.open(m.folder)[1]["android_build"] == intel, out
    rosetta[0] = True
    code, out = migrate(m.name)
    assert code == 0 and migrate.builds[-1] is True and layout.open(m.folder)[1]["android_build"]["reopen"], out


REAL_ANDROID_TOOLS = migrate_cli._android_tools


def test_step_6b_licence_refusals(tmp_path, monkeypatch, capsys):
    """A no to a device part's licence exits with nothing made; a no to a build-only licence falls back to source-only."""
    from harmonify import toolchain
    from harmonify.toolchain import android_sdk

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(migrate_cli, "_android_tools", REAL_ANDROID_TOOLS)
    monkeypatch.setattr(doctor, "early_failures", lambda kind=None: [])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        monkeypatch.delenv(var, raising=False)
    sdk_licence = android_sdk.Licence("android-sdk-license", "Terms and Conditions")
    other = android_sdk.Licence("android-sdk-arm-dbt-license", "Other terms")
    archive = android_sdk.Archive("https://dl.google.com/android/repository/x.zip", 10, "0" * 40)
    monkeypatch.setattr(android_sdk, "_index", {
        p: android_sdk.Remote(p, "1", other if p.startswith("build-tools") else sdk_licence, {"any": archive})
        for p in (*android_sdk.PACKAGES_EMULATOR, android_sdk.PACKAGE_ADB, "platforms;android-34",
                  "build-tools;35.0.0")})
    monkeypatch.setattr(toolchain, "install", lambda tool, **kw: pytest.fail(f"downloaded {tool.version}"))
    answers = {"If": True}  # the build-fix question: allowed
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) or answers[q.split()[0]])
    config.update(lambda data: data.update(auto_download="off"))
    adb_missing = [False]
    monkeypatch.setattr(migrate_cli.android_sdk, "user_has_emulator", lambda: False)
    from harmonify.agent.hmfy import settings
    monkeypatch.setattr(settings, "adb_missing", lambda: adb_missing[0])
    cool = project(tmp_path / "Cool")

    answers["Accept"] = False  # the emulator's licence
    code, out = migrate(cool)
    assert code == 1 and "only after you accept Google's licence" in out and "android_device phone" in out, out
    assert tree(migrate.top) == [] and not toolchain.tools_dir().exists() and migrate.runs == []
    answers |= {"Accept": True, "harmonify": False}  # the licence, then "no" to the size question
    code, out = migrate(cool)
    assert code == 1 and "can't go on without Android's tools" in out, out
    assert tree(migrate.top) == [] and not toolchain.tools_dir().exists() and migrate.runs == []

    monkeypatch.setattr(migrate_cli.android_sdk, "user_has_emulator", lambda: True)  # the device needs nothing
    monkeypatch.setattr(migrate_cli, "_build_parts", lambda root, record=None: ("build-tools;35.0.0",))
    answers["Accept"] = False
    code, out = migrate(cool)
    assert code == 0 and "won't be built: you didn't accept Google's licence android-sdk-arm-dbt-license" in out, out
    assert "No --apk given" not in out  # never said to build what won't be built
    [(m, record)] = migrate.runs
    fallback = {"outcome": "source-only", "why": "licence", "licence": "android-sdk-arm-dbt-license"}
    assert layout.open(m.folder)[1]["android_build"] == fallback
    migrate.asked.clear()
    code, out = migrate(m.name)
    assert code == 0 and len(migrate.runs) == 2 and "Accept Google's licence android-sdk-arm-dbt-license?" in \
        migrate.asked and layout.open(m.folder)[1]["android_build"] == fallback, out
    # a download refused under the screen (the `parts` fallback): a continue asks its size again, and a "no" keeps
    # the fallback and runs the migration without the build, never ending migrate
    parts = {"outcome": "source-only", "why": "parts", "parts": ["build-tools;35.0.0"]}
    layout.write_record(m, layout.open(m.folder)[1] | {"android_build": parts})
    answers |= {"Accept": True, "harmonify": False}
    code, out = migrate(m.name)
    assert code == 0 and len(migrate.runs) == 3 and "you didn't want the Android build's parts downloaded" in out, out
    assert layout.open(m.folder)[1]["android_build"] == parts
    # a stop inside the reopened build (step 3 cleared the reopen): a "no" now records that fallback again
    layout.write_record(m, layout.open(m.folder)[1] | {"android_build": {"outcome": "", "parts": parts["parts"]}})
    code, out = migrate(m.name)
    assert code == 0 and len(migrate.runs) == 4 and layout.open(m.folder)[1]["android_build"] == parts, out
    # the same stop inside a build a licence reopened (no parts carried): a "no" records the fallback, never ends
    layout.write_record(m, layout.open(m.folder)[1] | {"android_build": {"outcome": ""}})
    code, out = migrate(m.name)
    assert code == 0 and len(migrate.runs) == 5 and layout.open(m.folder)[1]["android_build"] == {
        "outcome": "source-only", "why": "parts"}, out
    # a build that never started, its licence refused at this continue: the licence fallback, and no build row
    layout.write_record(m, {k: v for k, v in layout.open(m.folder)[1].items() if k != "android_build"})
    config.update(lambda data: data.pop("android_licences", None))
    answers["Accept"] = False
    code, out = migrate(m.name)
    assert code == 0 and len(migrate.runs) == 6 and layout.open(m.folder)[1]["android_build"] == fallback, out
    assert migrate.builds[-1] is False

    config.update(lambda data: data.update(android_device="phone") or data.pop("android_licences", None))
    adb_missing[0] = True
    monkeypatch.setattr(migrate_cli, "_build_parts", lambda root, record=None: ("platforms;android-34",))
    code, out = migrate(project(tmp_path / "Other", app_id="com.example.other"))
    assert code == 1 and "only after you accept Google's licence" in out and "android_device phone" not in out, out
    assert len(migrate.runs) == 6


def test_start_questions_shrink_to_check_lines(monkeypatch):
    """The test account question and its typed fields shrink to one ✓ line each; no build-fix question comes first."""
    screen = on_screen(monkeypatch, ["2"])
    assert start.ask_account("OpenAI") == ("none", [])
    assert [plain(row) for row in screen.rows if row.strip()] == [
        "✓ Test account            None: features behind a login aren't checked"]
    monkeypatch.delenv("NO_COLOR", raising=False)  # bold shows as its code
    screen = on_screen(monkeypatch, ["1", *"tester", None, "enter", *"secret1", "enter", *"secret1", "enter",
                                     *"demo.example.org", "enter", "enter", "enter"])
    assert start.ask_account("OpenAI")[0] == "given"
    assert [plain(row) for row in screen.rows if row.strip()] == [  # the account's ✓ lines became one
        "✓ Test account            tester", "✓ Server                  demo.example.org",
        "✓ Another test account    No"]  # no label given: no line
    shots = list(screen.shots)
    drawn = [plain(row) for shot in shots for row in shot]  # the typed fields are blocks with no title of their own
    assert {plain(row).strip() for shot in shots for row in shot if "\x1b[1m" in row and "\x1b[90m" not in row} == {  # a title: no grey words
        t("start.account_ask"), t("start.account_another")}
    assert any("No test account in" in row for row in drawn) and not any("None" in row for row in drawn)
    assert any(row == "✓ Password                ••••••" for row in drawn)
    screen = on_screen(monkeypatch, ["1", *"tester", "enter", *"secret1", "enter", *"secret2", "enter", *"secret1",
                                     "enter", *"secret1", "enter", "enter", "enter", "enter"])  # no server: no line
    assert start.ask_account("OpenAI")[0] == "given"
    assert [plain(row) for row in screen.rows if row.strip()] == [  # said in between: nothing erased over it
        "✓ Test account            Yes", "✓ User name               tester", "✓ Password                ••••••",
        t("start.account_mismatch"), "✓ Password                ••••••", "✓ Another test account    No"]


def _ended(tmp_path, report=True):
    """A migration as its end screen reads it: 3 rows working, 1 blocked, 1 still open; a report and a confirmed
    final install on HM1."""
    from harmonify.migration import features
    from harmonify.migration.activity import State

    m = mig(tmp_path / "Cool_20261024-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "project": "/p/Cool"})
    with features.edit(m.data) as d:
        ids = [features.add(d, f"F{i}", "list", 1) for i in range(5)]
        features.verdict(d, ids[:3], "works", "", {}, 1)
        features.verdict(d, ids[3:4], "blocked", "needs NFC", {}, 1)
    if report:
        m.report.parent.mkdir(parents=True, exist_ok=True)
        m.report.write_text("r")
    records.append(m, "final-install", sync=True, ok=True, serial="HM1")
    return m, State(m, "Cool")


@pytest.mark.parametrize("reason, mark, step, resumed, end, minutes", [
    ("done", "✓", "To change the app", False, "10:19", 19),
    pytest.param("done", "✓", "To change the app", True, "10:19", 24, id="done-after-continue"),
    pytest.param("done", "✓", "To change the app", True, "09:50", 5, id="done-after-clock-rollback"),
    pytest.param("done", "✓", "To change the app", False, None, None, id="done-without-timing-records"),
    ("stopped", "‖", "To continue:", True, "10:19", 0),
    ("error", "✗", "To continue:", True, "10:19", 0),
    ("no-progress", "!", "What you can do:", False, "10:19", 19),
    ("final-build-failed", "✗", "To fix it:", False, "10:19", 19),
    ("plan-limit", "✗", "Before you continue:", True, "10:19", 0)])
def test_end_screen_order_per_outcome(tmp_path, reason, mark, step, resumed, end, minutes):
    """The end screen shows header, result, counts, next step, paths and the don't-share line, in that order."""
    m, state = _ended(tmp_path)
    if resumed:
        records.append(m, "run-start", t="2026-11-11T09:00:00Z")
        records.append(m, "pause", id="p1", t="2026-11-11T09:02:00Z")
        records.append(m, "resume", id="p1", t="2026-11-11T09:04:20Z")
        records.append(m, "run-end", t="2026-11-11T09:07:00Z", reason="stopped")
    if end is not None:
        records.append(m, "run-start", t="2026-11-11T10:00:00Z")
        records.append(m, "round", t="2026-11-11T10:19:00Z", start="2026-11-11T10:07:00Z", end="2026-11-11T10:19:00Z")
        records.append(m, "run-end", t=f"2026-11-11T{end}:00Z", reason=reason)
    records.append(m, "fix", sync=True)  # a fix whose step 8 kept the customer's own changes
    records.append(m, "own-changes", sync=True)
    lines = migrate_cli.end_screen(state, (reason, "boom"), width=100)
    final = reason in index.DONE
    own = t("end.own_changes", project=finish.target(m).name, command="")[:60]
    assert (own in " ".join(x.strip() for x in lines)) == (reason in ("done", "no-progress")), lines  # a build passed
    assert lines[0].startswith("harmonify  Cool → HarmonyOS") and len(lines[0]) == 100, lines
    if minutes is None:
        assert lines[0].endswith("run time not recorded"), lines[0]
    else:
        assert lines[0].endswith(("finished in " if reason in ("done", "final-build-failed") else "stopped after ")
                                 + f"{minutes} min"), lines[0]
    assert lines[1] == "" and lines[2].startswith(f" {mark} "), lines
    counts = next(i for i, line in enumerate(lines) if "Features:" in line)
    assert counts <= 4 and ("1 not finished" in lines[counts]) == final and ("1 to do" in lines[counts]) == (not final)
    at = next(i for i, line in enumerate(lines) if line.lstrip().startswith(step))
    paths = next(i for i, line in enumerate(lines) if line.lstrip().startswith(("Report", "Log")))
    assert (at > paths) if reason == "done" else (counts < at < paths), lines
    assert any(line.lstrip().startswith("Project") for line in lines) == final
    assert lines[-1] == " " + t("status.no_share") and lines[-2] == "", lines


def test_stopped_in_a_pause_names_what_is_still_wrong(tmp_path):
    """A stop during a phone-missing pause is said on its own line, with what is still wrong on a `!` line."""
    from harmonify.migration import pause

    m, state = _ended(tmp_path)

    def stop():
        raise agent_loop.Stopped("stopped")

    with pytest.raises(agent_loop.Stopped):
        pause.wait(m, "phone-missing", {"serial": "HM9", "kind": "harmonyos"}, stop, [0, 0], state)
    assert state.pause is None
    lines = migrate_cli.end_screen(state, ("stopped", ""), width=100)
    at = lines.index(" ‖ You stopped the migration. Progress is saved.")
    assert "HM9" not in "\n".join(lines[:at + 1])
    still = lines.index(" ! The HarmonyOS phone HM9 is still disconnected.")
    assert still > at and lines[still + 1] == "   Reconnect it with USB debugging on before you continue.", lines
    assert not any("HM9" in line for line in migrate_cli.end_screen(_ended(tmp_path / "b")[1], ("stopped", "")))


def test_an_error_in_a_pause_leaves_no_stopped_in(tmp_path):
    """Only a stop cuts a wait short for the end screen; an error in one leaves no open pause said."""
    from harmonify.migration import pause

    m, state = _ended(tmp_path)
    state.stopped_in = "an earlier wait's"

    def broken():
        raise RuntimeError("a bug")

    with pytest.raises(RuntimeError):
        pause.wait(m, "phone-missing", {"serial": "HM9", "kind": "harmonyos"}, broken, [0, 0], state)
    assert state.stopped_in is None and state.pause is None


@pytest.mark.parametrize("reason, text, said", [
    ("plan-limit", "You've reached your usage limit. Resets at 6:12 PM.",
     'Claude Code said: "You\'ve reached your usage limit. Resets at 6:12 PM."'),
    ("logged-out", "Not logged in", 'Claude Code said: "Not logged in"'),
    ("credit", "Credit balance is too low", 'Claude Code said: "Credit balance is too low"'),
    ("crash-loop", "stream disconnected", 'Claude Code said: "stream disconnected"'),
    ("error", "codex exited with code 1", "codex exited with code 1")])
def test_tool_message_is_on_its_own_line(tmp_path, reason, text, said):
    """harmonify's sentence first, under the red ✗; the tool's own words on the next line, never inside it."""
    _, state = _ended(tmp_path)
    lines = migrate_cli.end_screen(state, (reason, text), width=10**6)
    assert lines[2].startswith(" ✗ harmonify stopped the migration: ") and text not in lines[2], lines
    assert lines[3] == "     " + said, lines


def test_end_screen_doesnt_repeat_run_notices(tmp_path):
    """The end screen leaves out notices the live screen showed, and of set-back settings says only what needs the user."""
    from harmonify.migration import phones

    _, state = _ended(tmp_path)
    state.notices = [t("network.route_other", host="dl.google.com", proxy="http://10.0.0.2:3128")]
    devices = phones.Phones("", "")
    devices.said_back = [t("end.screens_restored"), t("end.rotation_locked", serial="HM1")]
    for reason in ("done", "stopped"):
        shown = "\n".join(migrate_cli.end_screen(state, (reason, ""), devices, 10**6))
        assert "dl.google.com" not in shown and t("end.screens_restored") not in shown
        assert f" ! {t('end.rotation_locked', serial='HM1')}" in shown


@pytest.mark.parametrize("confirmed_before, line", [(False, False), (True, True)])
def test_the_android_line_only_when_no_question_named_the_phone(tmp_path, monkeypatch, confirmed_before, line):
    """An Android phone confirmed at this start gets no second Android line; one confirmed before gets it."""
    from types import SimpleNamespace

    from harmonify.devices import matching

    migrate = migrate_cli

    monkeypatch.setattr(migrate.index, "add", lambda m, record: None)
    monkeypatch.setattr(migrate.index, "twin", lambda entry: None)
    phone = matching.Device("android", "P1", "device", "Pixel")
    if confirmed_before:
        matching.confirm(phone)

    def start(m, record, has_app, sign):
        matching.confirm(phone)  # the confirm question's yes
        return SimpleNamespace(source="P1", sign=None, start_screens=lambda: (_ for _ in ()).throw(KeyboardInterrupt),
                               set_back=lambda record: None)

    said = []
    monkeypatch.setattr(migrate.phones, "start", start)
    monkeypatch.setattr(migrate.terminal, "answered", lambda label, value: said.append((label, value)))
    with pytest.raises(KeyboardInterrupt):
        migrate._run(layout.Migration(tmp_path / "App"), {}, None, None, step3=True)
    assert said == ([("Android", "P1")] if line else []) and "P1" in config.phones()["android"]


def test_a_refused_file_name_never_drives_the_terminal(tmp_path, monkeypatch, capsys):
    """A terminal control in a project's file name prints escaped, while `.code` keeps the name for the agent."""
    control, escaped = ("\x9b", "\\x9b") if sys.platform == "win32" else ("\x1b", "\\x1b")
    root = tmp_path / "Cool"
    root.mkdir()
    bad = root / f"a{control}[2Jb.txt"
    bad.write_text("x")
    with denied(bad, 0, "RD"), pytest.raises(config.ConfigError) as caught:
        scaffold._copy(root, tmp_path / "copy")
    assert caught.value.key == "migrate.copy_unreadable" and control in str(caught.value.code)

    def refused(args):
        raise caught.value

    monkeypatch.setattr(cli, "_dispatch", refused)
    assert cli._main(["migrate"]) == 1
    err = capsys.readouterr().err
    assert control not in err and f"a{escaped}[2Jb.txt" in err


def test_error_text_escapes_the_names_and_keeps_the_message_lines():
    e = config.ConfigError.keyed("end.by_hand", command="harmonify migrate 'x\ny\x07'")
    assert terminal.error_text(e) == t("end.by_hand", command="harmonify migrate 'x\\x0ay\\x07'")
    assert terminal.error_text(config.ConfigError("one \x1b]0;title\x07\ntwo")) == "one \\x1b]0;title\\x07\ntwo"
    assert terminal.error_text(config.ConfigError.keyed("config.bad_choice", key="a\x1b", choices="en")) == \
        t("config.bad_choice", key="a\\x1b", choices="en")  # a value named key


def test_error_text_never_escapes_a_value_twice():
    """A value shown with !r is escaped by its repr alone; None and lists stay as they print."""
    e = config.ConfigError.keyed("config.rule_chars", what="x", path="/a\nb\x1b")
    assert terminal.error_text(e) == t("config.rule_chars", what="x", path="/a\nb\x1b")
    assert "\\x1b" in terminal.error_text(e) and "\x1b" not in terminal.error_text(e)
    assert terminal.error_text(config.ConfigError.keyed("config.not_absolute", what="x", raw=None)).endswith("None")


def test_names_in_the_other_messages_print_escaped(tmp_path, capsys):
    """Names in every other message, and values of any type, print escaped."""
    folder = tmp_path / "a\x1b[2Jb_20261024-100000"
    v = index.View(index.Entry("id", folder, "App\x1b]0;t\x07", ""), "newer", "0.3")
    ended = index.View(v.entry, "stopped", "error", runs=[{"type": "run-end", "reason": "error", "text": "x\x1b[2J"}])

    class Odd:
        def __str__(self):
            return "o\x9b2J"

    install_cli._left_out(str(folder))
    shown = [*map(plain, migrations.table([v])[1:]), migrations.hint(v), migrations._why(ended),
             migrations.continue_command(folder),
             signing.describe(signing.Trouble("profile_not_cert", {"profile": "a\x1b[2Jb.p7b"})),
             "".join(capsys.readouterr()), pause.cause_text("signing.profile_missing", {"app": "A\x1b[2J", "bundle": "b"}),
             t("migrate.copy_unreadable", path=Odd())]
    assert not any(c in s for s in shown for c in "\x1b\x9b\x07"), shown
    assert all("\\x1b" in s or "\\x9b" in s for s in shown), shown
    command = migrations.continue_command(folder)  # ANSI-C quoted: bash reads the ESC back
    assert command.startswith("harmonify migrate $'") and command.endswith("a\\x1b[2Jb_20261024-100000'")


def test_every_text_escapes_its_values_but_not_harmonify_s_own():
    """render escapes every value, keeps a nested text's line breaks, and leaves `.code` as it is."""
    assert t("doctor.sentence", text="a\nb\x1b") == "a\\x0ab\\x1b."
    inner = t("end.by_hand", command="harmonify migrate x")
    assert "\n" in inner and t("doctor.sentence", text=inner) == inner + "."  # a text in a text: as it is
    assert t("doctor.sentence", text=Own("one\ntwo")) == "one\ntwo."
    assert "\x1b" in config.ConfigError.keyed("migrate.copy_unreadable", path="a\x1b").code


def _weather(root, android="android"):
    """A folder holding an Android app (android/) and an iOS app (ios/Weather.xcodeproj), or the Android app two down."""
    project(root / android)
    (root / "ios/Weather.xcodeproj").mkdir(parents=True)
    (root / "ios/Weather.xcodeproj/project.pbxproj").write_text("{}\n")
    return root


def _which(root):
    return f"{root} holds an Android app and an iOS app. Which one should harmonify migrate?"


@pytest.mark.parametrize("android", ["android", "android/MyApp"])
def test_both_apps_takes_android_off_apple_silicon(tmp_path, monkeypatch, capsys, android):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: False)
    root = _weather(tmp_path / "Weather", android)
    code, out = migrate(root)
    assert code == 0 and _which(root) not in migrate.asked, out
    [(m, record)] = migrate.runs
    assert record["project"] == str(root / android)


@pytest.mark.parametrize("android", ["android", "android/MyApp"])
def test_both_apps_asks_which_on_a_mac(tmp_path, monkeypatch, capsys, android):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    rows = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: migrate.asked.append(title) or rows.append(
        options) or k["default"])
    root = _weather(tmp_path / "Weather", android)
    code, out = migrate(root)  # the default: the Android app
    assert code == 0 and migrate.asked[0] == _which(root), out
    assert rows[0] == [f"The Android app ({android}/)", "The iOS app (ios/Weather.xcodeproj)"]
    ios, root = [], _weather(tmp_path / "Other", android)  # Weather's migration is unfinished: a continue, unasked
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: 1)
    monkeypatch.setattr(migrate_cli, "_make", lambda root, *a, marker=None, **k: ios.append((root, marker)) or 1)
    assert migrate(root)[0] == 1 and ios == [(root, root / "ios/Weather.xcodeproj")]  # the folder given is copied


@pytest.mark.parametrize("apps", ["both", "android"])
def test_monorepo_folder_holding_both_apps_is_the_both_case(tmp_path, monkeypatch, capsys, apps):
    """An app folder inside a Gradle project holding both apps is the both case, and its Gradle root is migrated."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "source_apps", lambda: apps)
    rows = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: migrate.asked.append(title) or (
        "and an iOS app" in title and rows.append(options)) or (
        1 if "weather holds" in title and 1 not in k.get("disabled", ()) else k["default"]))
    mono = tmp_path / "Mono"
    for name in ("weather", "news"):
        app = project(mono / "apps" / name)
        (app / "settings.gradle").unlink()
        (app / f"ios/{name}.xcodeproj").mkdir(parents=True)
        (app / f"ios/{name}.xcodeproj/project.pbxproj").write_text("{}\n")
    (mono / "settings.gradle").write_text("include ':apps:weather:app', ':apps:news:app'\n")
    code, out = migrate(mono / "apps/weather")
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert record["project"] == str(mono)
    assert rows == [["The Android app (app/)", "The iOS app (ios/weather.xcodeproj)"]]
    rows.clear()
    assert migrate(mono / "apps/news")[0] == 0
    assert len(rows) == 1


def test_apk_takes_the_android_app_without_asking(tmp_path, monkeypatch, capsys):
    """--apk gives an Android app's APK: a folder holding both apps migrates its Android app with it, unasked."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    monkeypatch.setattr(config, "source_apps", lambda: "both")
    root = tmp_path / "Weather"
    project(root / "android", app_id="org.harmonify.fixture")
    (root / "ios/Weather.xcodeproj").mkdir(parents=True)
    (root / "ios/Weather.xcodeproj/project.pbxproj").write_text("{}\n")
    code, out = migrate(root, "--apk", Path(__file__).parent / "fixtures/minimal.apk")
    assert code == 0 and _which(root) not in migrate.asked, out
    assert "--apk is now --app. It still works for now; use --app from here on." in out  # the older name
    [(m, record)] = migrate.runs
    assert record["project"] == str(root / "android")


def test_a_split_apk_set_is_the_app_given(tmp_path, monkeypatch, capsys):
    """--app takes a split APK set: its base APK and parts are saved for the install, and an older harmonify refuses
    the migration (it would install the base alone), naming this version; an APK given when continuing takes the
    whole set's place, and a set given when continuing an older migration raises its format."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool", app_id="org.harmonify.fixture")
    fixtures = Path(__file__).parent / "fixtures"
    with zipfile.ZipFile(apks := tmp_path / "Cool.apks", "w") as z:
        z.write(fixtures / "minimal.apk", "splits/base-master.apk")
        z.write(fixtures / "split.apk", "splits/base-arm64_v8a.apk")
    code, out = migrate(root, "--app", apks)
    assert code == 0 and "it matches the APK's app ID org.harmonify.fixture" in out, out
    [(m, record)] = migrate.runs
    assert (m.records / "original-app.apk").read_bytes() == (fixtures / "minimal.apk").read_bytes()
    assert [p.read_bytes() for p in agent_loop.original_parts(m)] == [(fixtures / "split.apk").read_bytes()]
    assert record["format"] == layout.PARTS_FORMAT > layout.CHAT_FORMAT
    code, out = migrate(root, "--continue", "--app", fixtures / "minimal.apk")
    assert code == 0 and f"{m.name}'s saved APK never installed" in out, out
    assert agent_loop.original_parts(m) == [] and not list(m.records.glob("original-app-tmp-*"))
    layout.write_record(m, layout.open(m.folder)[1] | {"format": layout.OPEN_FORMAT, "harmonify": "0.40.0"})
    code, out = migrate(root, "--continue", "--app", apks)
    assert code == 0, out
    record = layout.open(m.folder)[1]
    assert record["format"] == layout.PARTS_FORMAT and record["harmonify"] == agent_loop._version() != "0.40.0"
    assert [p.read_bytes() for p in agent_loop.original_parts(m)] == [(fixtures / "split.apk").read_bytes()]


def test_an_app_bundle_is_made_into_the_apk_given(tmp_path, monkeypatch, capsys):
    """--app takes an App Bundle: its app ID picks the variant, bundletool is asked for after the checks, and the APK
    it makes is the one saved; a "no" to that download refuses the start."""
    from harmonify.android import given

    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool", app_id="org.harmonify.fixture")
    fixtures = Path(__file__).parent / "fixtures"
    real, asked = migrate_cli.toolchain.install, []

    def install(tool, **k):
        if tool.kind != "bundletool":
            return real(tool, **k)
        asked.append(k["ask"]("Download bundletool?"))
        if not asked[-1]:
            raise migrate_cli.toolchain.Declined

    monkeypatch.setattr(migrate_cli.toolchain, "install", install)
    monkeypatch.setattr(given, "_universal", lambda aab, data, rel: shutil.copyfile(fixtures / "minimal.apk", data / rel))
    migrate.answer = True
    code, out = migrate(root, "--app", fixtures / "minimal.aab")
    assert code == 0 and asked == [True] and "it matches the APK's app ID org.harmonify.fixture" in out, out
    [(m, record)] = migrate.runs
    assert (m.records / "original-app.apk").read_bytes() == (fixtures / "minimal.apk").read_bytes()
    assert record["format"] == layout.OPEN_FORMAT and agent_loop.original_parts(m) == []
    migrate.answer = False
    code, out = migrate(root, "--continue", "--app", fixtures / "minimal.aab")
    assert code == 1 and "harmonify needs bundletool to make an APK from" in out and len(migrate.runs) == 1, out


def test_zip_with_both_apps_asks_which(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    src = _weather(tmp_path / "src/Weather")
    files = {f"Weather/{p.relative_to(src).as_posix()}": p.read_text() for p in src.rglob("*") if p.is_file()}
    code, out = migrate(zipped(tmp_path / "Weather.zip", files))
    assert code == 0 and any("holds an Android app and an iOS app" in q for q in migrate.asked), out
    q = next(q for q in migrate.asked if "iOS app" in q)
    assert q == _which(tmp_path / "Weather.zip")  # the zip, never the folder it is unpacked into


@pytest.mark.parametrize("top", ["Weather/", ""])
def test_a_zips_unfinished_ios_migration_keeps_its_kind_unasked(tmp_path, monkeypatch, capsys, top):
    """The same zip with --continue continues its unfinished iOS migration unasked, matched on the unpacked folder."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True  # unpack it
    _ios_app(monkeypatch, tmp_path)
    src = _weather(tmp_path / "src/Weather")
    files = {f"{top}{p.relative_to(src).as_posix()}": p.read_text() for p in src.rglob("*") if p.is_file()}
    archive = zipped(tmp_path / "Weather.zip", files)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: migrate.asked.append(title) or (
        1 if "holds an Android app and an iOS app" in title else k["default"]))
    code, out = migrate(archive)
    assert code == 0 and _which(archive) in migrate.asked, out
    [(m, record)] = migrate.runs
    assert source_platform.recorded(m) == "ios" and record["module"] == "ios/Weather.xcodeproj"
    migrate.asked.clear()
    code, out = migrate(archive, "--continue")
    assert code == 0 and _which(archive) not in migrate.asked, (out, migrate.asked)  # a continue, unasked
    assert migrate.runs[-1][0] == m


def test_record_names_the_source_platform(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    assert migrate(project(tmp_path / "Cool"))[0] == 0
    [(m, record)] = migrate.runs
    assert record["source_platform"] == "android" and source_platform.recorded(m) == "android"


FLUTTER = "name: x\ndependencies:\n  flutter:\n    sdk: flutter\n"


@pytest.mark.parametrize("apps", ["both", "ios"])
def test_flutter_app_refused_before_asking_on_a_mac(tmp_path, monkeypatch, capsys, apps):
    """A Flutter app's ios/ is refused as Flutter without a question, also on an iOS-only Mac."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    monkeypatch.setattr(config, "source_apps", lambda: apps)
    root = _weather(tmp_path / "Weather")
    (root / "pubspec.yaml").write_text(FLUTTER)
    code, out = migrate(root)
    assert code == 1 and migrate.asked == [] and "is a Flutter app" in out, out


XCODE = {"App.xcodeproj/project.pbxproj": "{}\n"}
SEVERAL = {"a/A.xcodeproj/project.pbxproj": "{}\n", "b/B.xcodeproj/project.pbxproj": "{}\n"}
FLUTTER_IOS = {"pubspec.yaml": FLUTTER, "ios/Runner.xcodeproj/project.pbxproj": "{}\n",
               "macos/Runner.xcodeproj/project.pbxproj": "{}\n"}
REACT_NATIVE = {"ios/App.xcodeproj/project.pbxproj": "{}\n", "node_modules/react-native/ReactAndroid/build.gradle": "",
                "node_modules/react-native/settings.gradle": ""}
KMP_LIBRARY = {"settings.gradle": "include ':lib'\n", "lib/build.gradle": "apply plugin: 'com.android.library'\n",
               "sample-ios/S.xcodeproj/project.pbxproj": "{}\n"}


@pytest.mark.parametrize("given, files, key", [
    ("folder", XCODE, "migrate.ios_macos_only"), ("zip", XCODE, "migrate.ios_macos_only"),
    ("folder", SEVERAL, "migrate.ios_macos_only"), ("folder", FLUTTER_IOS, "migrate.ios_macos_only"),
    ("folder", REACT_NATIVE, "migrate.ios_macos_only"), ("zip", REACT_NATIVE, "migrate.ios_macos_only"),
    ("folder", KMP_LIBRARY, "migrate.no_app_module"),
])
def test_ios_only_refused_before_setup(tmp_path, monkeypatch, capsys, given, files, key):
    """An app this computer can't migrate is refused before setup, a zip by its names, never unpacked."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: False)
    monkeypatch.setattr(setup, "gate", lambda *a, **k: pytest.fail("setup ran first"))
    app = tmp_path / "App"
    for name, text in files.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text(text)
    if given == "zip":
        app = zipped(tmp_path / "App.zip", {**{f"App/{n}": v for n, v in files.items()}, "__MACOSX/._App": ""})
    code, out = migrate(app)
    assert code == 1 and migrate.asked == [], out
    assert t(key, path=app) in out, out


def test_zip_with_both_apps_not_refused_before_setup_off_apple_silicon(tmp_path, monkeypatch, capsys):
    """A Gradle file in the zip: it may hold an Android app, so it is unpacked and its Android app migrated."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    monkeypatch.setattr(source_platform, "ios_host", lambda: False)
    src = _kmp(tmp_path / "src/Kmp")
    code, out = migrate(zipped(tmp_path / "Kmp.zip", {f"Kmp/{p.relative_to(src).as_posix()}": p.read_text()
                                                       for p in src.rglob("*") if p.is_file()}))
    assert code == 0 and len(migrate.runs) == 1, out


def test_xcodeproj_given_refused_before_setup(tmp_path, monkeypatch, capsys):
    """harmonify migrate App/App.xcodeproj off Apple silicon: read as its folder, so refused before setup too."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: False)
    monkeypatch.setattr(setup, "gate", lambda *a, **k: pytest.fail("setup ran first"))
    (tmp_path / "App/App.xcodeproj").mkdir(parents=True)
    code, out = migrate(tmp_path / "App/App.xcodeproj")
    assert code == 1 and "iOS apps migrate on a Mac with Apple silicon only" in out, out


def test_zip_of_a_root_with_files_on_top_keeps_its_root(tmp_path, monkeypatch, capsys):
    """settings.gradle at the zip's top beside one folder: the root stays the top, never app/ alone."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    src = project(tmp_path / "src/Cool")
    files = {p.relative_to(src).as_posix(): p.read_text() for p in src.rglob("*") if p.is_file()}
    assert migrate(zipped(tmp_path / "Cool.zip", files))[0] == 0
    [(m, record)] = migrate.runs
    assert record["module"] == ":app"


def _ios_app(monkeypatch, tmp_path, xcode_found=True):
    """An iOS-only folder on an Apple-silicon Mac, its Xcode project read as Xcode would."""
    from harmonify.android.project import Project, Variant
    from harmonify.ios import project as ios_project
    from harmonify.toolchain import xcode
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    root = tmp_path / "Weather"
    (root / "ios/Weather.xcodeproj").mkdir(parents=True)
    (root / "ios/Weather/App.swift").parent.mkdir(parents=True)
    (root / "ios/Weather/App.swift").write_text("@main struct App {}\n")
    monkeypatch.setattr(ios_project, "read", lambda r, marker, device="simulator": Project(r, (Variant(
        Path(os.path.relpath(marker, r)).as_posix(), "Weather", "com.niazoff.Weather", "", "1.0",
        (Path(os.path.relpath(marker, r)).as_posix(), "Weather")),), "Weather"))
    x = xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26) if xcode_found else None
    monkeypatch.setattr(xcode, "installed", lambda: x)
    monkeypatch.setattr(xcode, "runtimes", lambda x: [xcode.Runtime("r", "iOS 26.3", (26, 3), ("iPhone 17",))])
    monkeypatch.setattr(ios_project, "bundle_ids", lambda r, v: {v.app_id})  # each configuration's: Debug's only
    return root


def test_ios_migration_is_created(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(migrate_cli, "_android_tools", lambda kind, also: pytest.fail("Android tools for iOS"))
    root = _ios_app(monkeypatch, tmp_path)
    code, out = migrate(root)
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert (record["source_platform"], record["module"], record["variant"], record["app_id"], record["project"],
            record["target"]) == ("ios", "ios/Weather.xcodeproj", "Weather", "com.niazoff.Weather", str(root),
                                  ["ios/Weather.xcodeproj", "Weather"])  # the anchors read the app's target
    assert (m.work / "source/ios/Weather/App.swift").is_file()
    assert not any("build fails" in q for q in migrate.asked)  # the AI fixes a failed build unasked
    assert migrate.builds == [True]  # step 3 builds it with Xcode
    assert t("start.done.project_ios") in out and t("start.done.project") not in out
    assert "No --apk given" not in out


def test_ios_without_xcode_is_blocked(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path, xcode_found=False)
    code, out = migrate(root)
    assert code == 1 and migrate.runs == [] and "Xcode isn't installed" in out, out


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_ios_app_given_with_apk(tmp_path, monkeypatch, capsys):
    """A Simulator build, as a .app, a zipped .app, an .ipa or in an Xcode archive, zipped or not: saved where step 3
    puts its build, so it doesn't build."""
    from harmonify.android import build
    from harmonify.ios import given

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(given, "entitlements", lambda app: {})
    root = _ios_app(monkeypatch, tmp_path)
    app = ios_app(tmp_path / "ci")
    for i, src in enumerate((app, zipped_app(app, tmp_path / "Weather.zip"),
                             zipped_app(app, tmp_path / "Weather.ipa", "Payload/"),
                             archived(app, tmp_path / "Weather.xcarchive"),
                             zipped_app(archived(app, tmp_path / "shared/Weather.xcarchive"),
                                        tmp_path / "Weather.xcarchive.zip"))):
        code, out = migrate(root, "--app", src)
        assert code == 0 and "Using scheme Weather: it matches the app's bundle ID com.niazoff.Weather" in out, out
        m, record = migrate.runs[-1]
        assert (m.records / "original-app.app/Weather").stat().st_mode & 0o111 and not build.pending(m, record)
        assert "source_apk_built" not in record  # never deleted at done as harmonify's own build
        assert len(migrate.runs) == i + 1


@pytest.mark.parametrize("make, said", [
    (lambda tmp: Path(__file__).parent / "fixtures/minimal.apk",
     "is an Android app: this project is an iOS app, so give its .ipa, .app or Xcode archive (.xcarchive)"),
    (lambda tmp: zipped(tmp / "notes.zip", {"notes.txt": "x"}),
     "isn't an iOS app: an .ipa, a .app or an Xcode archive (.xcarchive), or a zip of one"),
    # a framework's archive: Products/Library, no app
    (lambda tmp: (tmp / "Kit.xcarchive/Products/Library").mkdir(parents=True) or tmp / "Kit.xcarchive",
     "is an Xcode archive with no app in it"),
    (lambda tmp: ios_app(tmp, bundle="com.other.App"), "That app is another app: its bundle ID is com.other.App"),
    (lambda tmp: ios_app(tmp, family=(2,)), "the iOS app is made for iPad only"),
    (lambda tmp: ios_app(tmp, platform="iphoneos", cryptid=1), "comes from the App Store and is encrypted"),
    (lambda tmp: ios_app(tmp, platform="iphoneos"), "That app is built for iPhones, not the iOS Simulator"),
    (lambda tmp: ios_app(tmp), "built for the iOS Simulator, and this migration runs on your iPhone"),
    (lambda tmp: ios_app(tmp, bundle="com.niazoff.Weather.beta"), "its bundle ID is com.niazoff.Weather.beta"),
])
def test_ios_app_refused(tmp_path, monkeypatch, capsys, make, said):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    if "iPhone" in said and "iPhones" not in said:  # a migration on the iPhone
        value = config.value
        monkeypatch.setattr(config, "value", lambda k: "iphone" if k == "ios_device" else value(k))
    (given := tmp_path / "given").mkdir()
    code, out = migrate(root, "--app", make(given))
    assert code == 1 and migrate.runs == [] and said in out, out


def test_ios_app_refused_for_android_and_as_the_project(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    app = ios_app(tmp_path / "ci")
    code, out = migrate(project(tmp_path / "Cool"), "--app", app)
    assert code == 1 and ("is an iOS app: this project is an Android app, so give its APK, App Bundle (.aab) or set"
                          " of APKs (.apks, .xapk or .apkm)") in out, out
    code, out = migrate(zipped_app(app, tmp_path / "Weather.ipa", "Payload/"))
    assert code == 1 and "is an iOS app package: harmonify needs the app's source code" in out, out
    assert migrate.runs == []


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_continue_with_an_ios_app(tmp_path, monkeypatch, capsys):
    """Android's rules: given to a migration that ran without its original, ignored once one ran."""
    from harmonify.ios import given

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(given, "entitlements", lambda app: {})
    root = _ios_app(monkeypatch, tmp_path)
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    code, out = migrate(root, "--continue", "--app", ios_app(tmp_path / "device", platform="iphoneos"))
    assert code == 1 and "built for iPhones, not the iOS Simulator" in out, out
    code, out = migrate(root, "--continue", "--app", ios_app(tmp_path / "ci"))
    assert code == 0 and f"{m.name} ran without the original app; harmonify installs this app" in out, out
    assert migrate.runs[-1][0] == m and (m.records / "original-app.app/Weather").is_file()
    records.append(m, "original-app", installed=False, device="udid", why="crashed", clean=True, simulator=True)
    layout.write_record(m, layout.open(m.folder)[1] | {"source_apk_built": True})  # as if harmonify had built it
    code, out = migrate(root, "--continue", "--app", ios_app(tmp_path / "second"))
    assert code == 0 and f"{m.name}'s saved app never started; harmonify saves this one" in out, out
    assert "source_apk_built" not in layout.open(m.folder)[1]  # the user's app: never deleted at done
    records.append(m, "original-app", installed=True, device="udid", why="", clean=True, simulator=True)
    code, out = migrate(root, "--continue", "--app", ios_app(tmp_path / "other"))
    assert code == 0 and f"The app is ignored: {m.name} already has its original app." in out, out


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_ios_app_takes_the_ios_app_without_asking(tmp_path, monkeypatch, capsys):
    from harmonify.ios import given

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(given, "entitlements", lambda app: {})
    root = _ios_app(monkeypatch, tmp_path)
    project(root / "android", app_id="org.harmonify.fixture")
    code, out = migrate(root, "--app", ios_app(tmp_path / "ci"))
    assert code == 0 and _which(root) not in migrate.asked, out
    assert migrate.runs[0][1]["source_platform"] == "ios"


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_ios_app_matches_any_configurations_bundle_id(tmp_path, monkeypatch, capsys):
    """An archived .ipa is Release's: its bundle ID is Release's, never Debug's (com.x.app.debug)."""
    from harmonify.ios import given
    from harmonify.ios import project as ios_project

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(given, "entitlements", lambda app: {})
    root = _ios_app(monkeypatch, tmp_path)
    monkeypatch.setattr(ios_project, "bundle_ids", lambda r, v: {v.app_id, "com.niazoff.WeatherRelease"})
    code, out = migrate(root, "--app", ios_app(tmp_path / "ci", bundle="com.niazoff.WeatherRelease"))
    assert code == 0 and "Using scheme Weather: it matches the app's bundle ID com.niazoff.WeatherRelease" in out, out
    assert agent_loop._package(migrate.runs[-1][0]) == "com.niazoff.WeatherRelease"  # what hmfy's commands name


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_ios_app_matches_a_scheme_whose_bundle_id_isnt_read(tmp_path, monkeypatch, capsys):
    """A Swift package's bundle ID computed in code: unknown, so any app matches it, as Android's unknown app_id."""
    from harmonify.android.project import Project
    from harmonify.ios import given
    from harmonify.ios import project as ios_project

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(given, "entitlements", lambda app: {})
    root = _ios_app(monkeypatch, tmp_path)
    monkeypatch.setattr(ios_project, "read", lambda r, marker, device="simulator": Project(r, (Variant(
        "ios/Weather.xcodeproj", "Weather", None, "", "1.0", ("ios/Weather.xcodeproj", "Weather")),), "Weather"))
    monkeypatch.setattr(ios_project, "bundle_ids", lambda r, v: set())
    code, out = migrate(root, "--app", ios_app(tmp_path / "ci", bundle="dev.x.spring"))
    assert code == 0 and "Using scheme Weather" in out, out
    assert "can't read this scheme's bundle ID" in out and "Gradle" not in out, out


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_ios_app_matches_a_known_scheme_before_one_whose_bundle_id_isnt_read(tmp_path, monkeypatch, capsys):
    """apk_variants' order: a known ID's match (exact, else another configuration's) first, the unknown ones after."""
    from harmonify.android.project import Project
    from harmonify.ios import given
    from harmonify.ios import project as ios_project

    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(given, "entitlements", lambda app: {})
    root = _ios_app(monkeypatch, tmp_path)
    target = ("ios/Weather.xcodeproj", "Weather")
    monkeypatch.setattr(ios_project, "read", lambda r, marker, device="simulator": Project(r, (
        Variant("ios/Weather.xcodeproj", "Demo", None, "", "1.0", target),
        Variant("ios/Weather.xcodeproj", "Weather", "com.niazoff.Weather", "", "1.0", target)), "Weather"))
    monkeypatch.setattr(ios_project, "bundle_ids", lambda r, v: {
        "com.niazoff.Weather", "com.niazoff.WeatherRelease"} if v.app_id else set())
    for bundle in ("com.niazoff.WeatherRelease", "com.niazoff.Weather"):
        code, out = migrate(root, "--app", ios_app(tmp_path / bundle, bundle=bundle))
        assert code == 0 and migrate.runs[-1][1]["variant"] == "Weather", out  # asked, Weather the default


def test_a_damaged_apk_is_refused_not_a_traceback(tmp_path):
    """zipfile's own errors on a damaged APK (a version it can't read, a broken UTF-8 name): main's refusal."""
    raw = bytearray((Path(__file__).parent / "fixtures/minimal.apk").read_bytes())
    at = raw.rfind(b"PK\x05\x06")
    first = int.from_bytes(raw[at + 16:at + 20], "little")  # the central directory's first entry
    for i, (offset, value) in enumerate(((6, 0xFF), (46, 0xFF))):  # its version needed; its name's first byte
        bad = bytearray(raw)
        bad[first + offset] = value
        if offset == 46:
            bad[first + 9] |= 0x08  # flags: the name is UTF-8 (bit 11, in their second byte)
        (path := tmp_path / f"bad{i}.apk").write_bytes(bad)
        with pytest.raises(config.ConfigError) as e:
            migrate_cli._fits(migrate_cli._apk(str(path)), "android")  # an Android project's
        assert e.value.key == "migrate.apk_bad", e.value


def test_ios_record_matches_no_android_device(monkeypatch, tmp_path):
    """No Android phone matched and no emulator for an iOS app: nothing Android is booted or asked about."""
    from harmonify.migration import phones
    monkeypatch.setattr(phones, "restore_connected", lambda: ([], [], []))
    monkeypatch.setattr(phones.matching, "start", lambda k, *a, **kw: pytest.fail(f"{k} matched") if k == "android"
                        else None)
    monkeypatch.setattr(phones.servers, "start_servers", lambda *a: None)
    monkeypatch.delenv("HARMONIFY_SOURCE_DEVICE", raising=False)
    record = {"source_platform": "ios", "run": {"android_device": "phone"}, "ai": "claude"}
    p = phones.start(mig(tmp_path), record, True)
    assert p.source == "" and "android" not in p.kinds()


def test_ios_continue_does_no_android_work(tmp_path, monkeypatch, capsys):
    """Continuing an iOS migration does no Android work, checks Xcode again, and runs its pending build."""
    from harmonify import doctor as doctor_mod
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    assert migrate(root)[0] == 0
    monkeypatch.setattr(migrate_cli, "_android_tools", lambda kind, also: pytest.fail("Android step 6b"))
    monkeypatch.setattr(migrate_cli, "_build_sizes", lambda *a, **k: pytest.fail("Gradle sizes"))
    checked = []
    monkeypatch.setattr(doctor_mod, "xcode_lines", lambda: checked.append("xcode") or [])
    code, out = migrate(root, "--continue")
    assert code == 0 and checked == ["xcode"] and migrate.builds == [True, True], out
    assert len(migrate.runs) == 2 and migrate.runs[1][0] == migrate.runs[0][0]  # the same migration, continued


def test_ios_continue_never_asks_the_build_fix_question(tmp_path, monkeypatch, capsys):
    """A continue whose iOS build runs now asks no build-fix question and records none, nor Gradle's private-repo one."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    assert migrate(root)[0] == 0 and not any("build fails" in q for q in migrate.asked)  # a new one: none either
    m = migrate.runs[0][0]
    record = layout.open(m.folder)[1]
    assert "build_fix" not in record["answers"]
    monkeypatch.setattr(migrate_cli, "_repositories_again", lambda *a: pytest.fail("Gradle's repositories"))
    migrate.asked.clear()
    code, out = migrate(root, "--continue")
    assert code == 0 and not any("build fails" in q for q in migrate.asked), (migrate.asked, out)
    assert "build_fix" not in layout.open(m.folder)[1]["answers"]
    assert migrate.runs[-1][0] == m  # continued, not a new one


def test_ios_continue_after_a_good_build_builds_nothing(tmp_path, monkeypatch, capsys):
    """A continue after a good iOS build builds nothing and renders its report."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    assert migrate(root)[0] == 0
    m = migrate.runs[0][0]
    (m.records / "original-app.app").mkdir()
    (m.records / "original-app.app/Info.plist").write_bytes(b"plist")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_apk_built": True, "android_build": {
        "outcome": "built", "why": "", "variant": "Weather", "xcode": "26.3"}})
    monkeypatch.setattr(migrate_cli, "_android_tools", lambda kind, also: pytest.fail("Android step 6b"))
    monkeypatch.setattr(migrate_cli, "_build_sizes", lambda *a, **k: pytest.fail("Gradle sizes"))
    migrate.asked.clear()
    code, out = migrate(root, "--continue")
    assert code == 0 and migrate.builds == [True, False] and migrate.asked == [], out
    from harmonify.report import render

    assert "Built by harmonify from your project (debug, Weather)" in render.render(m)


def test_an_old_xcode_ending_reopens_once_xcode_is_updated(tmp_path, monkeypatch, capsys):
    """An old-Xcode ending reopens only once Xcode is updated."""
    from harmonify.toolchain import xcode

    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    assert migrate(root)[0] == 0
    m = migrate.runs[0][0]
    layout.write_record(m, layout.open(m.folder)[1] | {"android_build": {
        "outcome": "source-only", "why": "xcode_old", "text": "26.3"}})
    for major, builds in ((26, False), (27, True)):
        monkeypatch.setattr(xcode, "installed", lambda major=major: xcode.Xcode(tmp_path / "X.app", f"{major}.1", major))
        code, out = migrate(m.name)
        assert code == 0 and migrate.builds[-1] is builds, out


def test_a_built_ios_app_goes_at_done(tmp_path):
    """A built iOS original, a folder, goes at done with everything in it."""
    m = mig(tmp_path / "Weather_20261104-120000")
    (m.records / "original-app.app/Frameworks").mkdir(parents=True)
    (m.records / "original-app.app/Info.plist").write_bytes(b"plist")
    layout.write_record(m, {"format": 1, "id": "abc", "source_platform": "ios", "source_apk_built": True})
    migrate_cli.at_done(m, layout.open(m.folder)[1])
    assert not (m.records / "original-app.app").exists()


def test_xcodeproj_given_copies_its_folder(tmp_path, monkeypatch, capsys):
    """harmonify migrate ios/Weather.xcodeproj: the folder holding it is the app, never the bundle alone."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    code, out = migrate(root / "ios/Weather.xcodeproj")
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert (record["project"], record["module"]) == (str(root / "ios"), "Weather.xcodeproj")
    assert (m.work / "source/Weather/App.swift").is_file()


def test_named_xcodeproj_is_the_one_read(tmp_path, monkeypatch, capsys):
    """harmonify migrate ios/Widget.xcodeproj beside ios/Weather.xcodeproj: Widget is read, not the first by name."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    (root / "ios/Widget.xcodeproj").mkdir()
    assert migrate(root / "ios/Widget.xcodeproj")[0] == 0
    [(_, record)] = migrate.runs
    assert (record["project"], record["module"]) == (str(root / "ios"), "Widget.xcodeproj")

@pytest.mark.parametrize("named, read, ios", [("Widget.xcodeproj", "Widget.xcodeproj", True),
                                              ("Weather.xcodeproj", "Weather.xcworkspace", True),
                                              ("Widget.xcodeproj", ":app", False)])
def test_a_named_project_beside_a_workspace(tmp_path, monkeypatch, capsys, named, read, ios):
    """The workspace beside it is read for a project it holds (CocoaPods'), never for another one named."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    (root / "ios/Widget.xcodeproj").mkdir()
    (root / "ios/Weather.xcworkspace").mkdir()
    (root / "ios/Weather.xcworkspace/contents.xcworkspacedata").write_text(
        '<Workspace version = "1.0">\n<FileRef location = "group:Weather.xcodeproj"></FileRef>\n'
        '<FileRef location = "group:Pods/Pods.xcodeproj"></FileRef>\n</Workspace>\n')
    if not ios:
        project(root)
        monkeypatch.setattr(source_platform, "ios_host", lambda: False)
        read_text = Path.read_text

        def text(path, *args, **kwargs):
            if path == root / "ios/Weather.xcworkspace/contents.xcworkspacedata":
                pytest.fail("read workspace metadata when iOS is unavailable")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", text)
    assert migrate(root / "ios" / named)[0] == 0
    [(_, record)] = migrate.runs
    assert record["module"] == read

@pytest.mark.parametrize("given", ["", "ios"])
@pytest.mark.parametrize("app, file, text", [
    ("Flutter", "pubspec.yaml", "name: w\ndependencies:\n  flutter:\n    sdk: flutter\n"),
    ("React Native", "package.json", '{"dependencies": {"react-native": "0.76.0"}}')])
def test_a_cross_platform_apps_ios_folder_is_refused(tmp_path, monkeypatch, capsys, given, app, file, text):
    """Flutter's or React Native's ios/ is only their shell: refused, its own folder or the app's given."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    (root / file).write_text(text)
    code, out = migrate(root / given if given else root)
    assert code != 0 and not migrate.runs and f"is a {app} app: harmonify migrates native iOS apps only" in out, out

def test_an_ios_only_mac_creates_an_ios_migration(tmp_path, monkeypatch, capsys):
    """A Mac set up for iOS apps only: _make checks the iOS kind, never Android's, before an iOS migration."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = _ios_app(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "source_apps", lambda: "ios")
    code, out = migrate(root)
    assert code == 0 and len(migrate.runs) == 1, out

def _kmp(root):
    """A Kotlin Multiplatform app: the Gradle root holds the iOS app in iosApp/."""
    project(root)
    (root / "iosApp/iosApp.xcodeproj").mkdir(parents=True)
    (root / "iosApp/iosApp.xcodeproj/project.pbxproj").write_text("{}\n")
    return root


def test_both_apps_at_the_root_names_it_dot(tmp_path, monkeypatch, capsys):
    """The Android app is the folder given: its row says ./, never the folder's own name."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    rows = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: rows.append(options) or k["default"])
    assert migrate(_kmp(tmp_path / "Kmp"))[0] == 0
    assert rows == [["The Android app (./)", "The iOS app (iosApp/iosApp.xcodeproj)"]]


@pytest.mark.parametrize("folder, marker", [("iosApp", "iosApp/iosApp.xcodeproj"), ("ios", "ios/Kmp/Kmp.xcodeproj"),
                                            ("app/ios/Weather", "app/ios/Weather/Weather.xcodeproj"),
                                            ("app/ios", "app/ios/Weather/Weather.xcodeproj")])
def test_ios_folder_inside_an_android_project_takes_ios(tmp_path, monkeypatch, capsys, folder, marker):
    """Pointing at an iOS folder inside an Android project takes the iOS app with no question."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    ios = []
    monkeypatch.setattr(migrate_cli, "_make", lambda root, *a, marker=None, **k: ios.append((root, marker)) or 1)
    root = project(tmp_path / "Kmp")
    (root / marker).mkdir(parents=True)
    (root / marker / "project.pbxproj").write_text("{}\n")
    assert migrate(root / folder)[0] == 1
    assert migrate.asked == [] and ios == [(root, root / marker)]  # the Gradle root copied, Xcode's project read


@pytest.mark.parametrize("kind, cont, then, state", [("android", True, "both", "stopped"),
                                                     ("ios", True, "both", "stopped"),
                                                     ("android", False, "both", "stopped"),
                                                     ("ios", True, "android", "stopped"),
                                                     ("ios", True, "both", "nested"),
                                                     ("android", False, "both", "done"),
                                                     ("android", False, "both", "missing"),
                                                     ("android", True, "both", "newest-missing"),
                                                     ("ios", True, "both", "newest-missing"),
                                                     ("android", True, "both", "old-missing"),
                                                     ("android", True, "both", "copy-missing"),
                                                     ("ios", True, "both", "copy-missing"),
                                                     ("android", True, "both", "other-missing"),
                                                     ("android", True, "both", "unknown-id-missing"),
                                                     ("android", True, "both", "variant-missing"),
                                                     ("android", True, "both", "module-missing"),
                                                     ("android", True, "both", "unknown-variant-missing"),
                                                     ("android", True, "both", "unknown-module-missing")])
def test_a_continue_of_an_app_holding_both_keeps_its_kind_unasked(tmp_path, monkeypatch, capsys, kind, cont, then,
                                                               state):
    """--continue on a both-kinds folder keeps the unfinished migration's kind unasked; a new one asks again."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    root = _kmp(tmp_path / "Kmp")
    if state == "variant-missing":
        project(root, flavors="productFlavors { free {} paid {} }")
    elif state == "module-missing":
        (root / "settings.gradle").write_text("include ':app', ':other'\n")
        shutil.copytree(root / "app", root / "other")
    which = t("migrate.which_app_ios", path=root)
    questions = {which}
    chosen, variant_choice = kind, None

    def pick(title, options, **kw):
        migrate.asked.append(title)
        if title in questions:
            i = ("android", "ios").index(chosen)
            if i not in kw.get("disabled", ()):
                return i
        if title == t("migrate.pick") and variant_choice is not None:
            return variant_choice
        return kw["default"]

    monkeypatch.setattr(terminal, "menu", pick)
    assert migrate(root)[0] == 0 and which in migrate.asked
    if state == "done":
        m = migrate.runs[0][0]
        records.append(m, "run-start", sync=True)
        records.append(m, "run-end", sync=True, reason="done", n=1)
        migrate.answer = True
    elif state == "nested":  # the migrations folder moved inside the project since
        monkeypatch.setattr(config, "migrations_path", lambda: root / "migrations")
    elif state == "missing":
        scaffold.remove(migrate.runs[0][0].folder)
        chosen = "ios"
    elif state.endswith("missing"):
        second = root
        if state in ("copy-missing", "other-missing"):
            second = shutil.copytree(root, tmp_path / "Kmp2")
            if state == "other-missing":
                project(second, app_id="com.example.other")
            questions.add(t("migrate.which_app_ios", path=second))
        if state in ("variant-missing", "module-missing"):
            variant_choice = 1
        assert migrate(second)[0] == 0
        assert len(migrate.runs) == 2
        variant_choice = None
        if state == "variant-missing":
            assert [r["variant"] for _, r in migrate.runs] == ["freeDebug", "paidDebug"]
        elif state == "module-missing":
            assert [r["module"] for _, r in migrate.runs] == [":app", ":other"]
        if state.startswith("unknown-"):
            m, record = migrate.runs[-1]
            field = {"unknown-id-missing": "app_id", "unknown-variant-missing": "variant",
                     "unknown-module-missing": "module"}[state]
            record = record | {field: ""}
            m.record_file.write_text(json.dumps(record))
            index.add(m, record)
        scaffold.remove(migrate.runs[0 if state == "old-missing" else -1][0].folder)
        if state != "old-missing" and state != "other-missing":
            chosen = "ios" if kind == "android" else "android"
    migrate.asked.clear()
    monkeypatch.setattr(config, "source_apps", lambda: then)
    code, out = migrate(root, *["--continue"] * cont)
    asked = not cont or then != "both" or state not in ("stopped", "nested", "old-missing", "other-missing")
    assert (which in migrate.asked) is asked, migrate.asked
    before = [kind] * (2 if state.endswith("missing") and state != "missing" else 1)
    if cont and asked:  # its kind couldn't be kept: the app picked has nothing to continue, and nothing is made
        shown = f'"{root}"' if os.name == "nt" else shlex.quote(str(root))  # every Windows path quoted
        assert code != 0 and t("rules.nothing_to_continue", project=shown) in " ".join(out.split())
        assert len(migrate.runs) == len(before), out
        return
    assert code == 0, out
    assert [r.get("source_platform", "android") for _, r in migrate.runs] == before + [chosen if then == "both" else then]


@pytest.mark.parametrize("named", ["ZApp.xcodeproj", "ZApp.xcworkspace"])
def test_an_xcode_project_named_beside_a_framework_project_is_the_ios_app(tmp_path, monkeypatch, capsys, named):
    """A named Xcode project beside a framework project is the iOS app judged, so the both question is asked."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    repo = project(tmp_path / "Repo")
    for name, kind in (("AFramework", "framework"), ("ZApp", "application")):
        (repo / f"{name}.xcodeproj").mkdir()
        (repo / f"{name}.xcodeproj/project.pbxproj").write_text(f'{{ productType = "com.apple.product-type.{kind}"; }}\n')
    if named.endswith(".xcworkspace"):
        (repo / named).mkdir()
        (repo / named / "contents.xcworkspacedata").write_text(
            '<Workspace><FileRef location="group:ZApp.xcodeproj"/></Workspace>')
    assert migrate(repo)[0] == 0  # its unfinished Android migration can't answer for the named iOS file below
    assert source_platform.recorded(migrate.runs[0][0]) == "android"
    rows = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: rows.append(options) or 1)  # the iOS app
    assert migrate(repo / named)[0] == 0
    assert rows == [["The Android app (./)", f"The iOS app ({named})"]]
    m, record = migrate.runs[-1]
    assert source_platform.recorded(m) == "ios" and (record["project"], record["module"]) == (str(repo), named)
    rows.clear()
    assert migrate(repo / named, "--continue")[0] == 0 and not rows and migrate.runs[-1][0] == m


def test_an_unfinished_ios_migration_is_matched_by_its_whole_path(tmp_path, monkeypatch, capsys):
    """An unfinished iOS migration is matched by its whole path, never the same file name at another depth."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    mono = tmp_path / "Mono"
    weather = project(mono / "apps/weather")
    (weather / "settings.gradle").unlink()
    (mono / "settings.gradle").write_text("include ':apps:weather:app'\n")
    for folder in (mono, weather):
        (folder / "ios/App.xcodeproj").mkdir(parents=True)
        (folder / "ios/App.xcodeproj/project.pbxproj").write_text("{}\n")
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: migrate.asked.append(title) or (
        1 if "holds an Android app and an iOS app" in title else k["default"]))  # the iOS app, each time
    assert migrate(mono)[0] == 0 and [r["module"] for _, r in migrate.runs] == ["ios/App.xcodeproj"]
    migrate.asked.clear()
    assert migrate(weather)[0] == 0 and _which(weather) in migrate.asked  # asked, not answered by Mono's
    assert migrate.runs[-1][1]["module"] == "apps/weather/ios/App.xcodeproj"


@pytest.mark.parametrize("given", ["folder", "zip"])
def test_an_ios_only_kmp_app_is_migrated_whole_on_a_mac(tmp_path, monkeypatch, capsys, given):
    """On a Mac an iOS-only KMP app's root is the iOS app, migrated whole with gradlew and the shared code."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True  # unpack the zip
    _ios_app(monkeypatch, tmp_path)
    files = {"settings.gradle.kts": 'include(":shared")\n', "gradlew": "#!/bin/sh\n",
             "shared/build.gradle.kts": 'plugins { id("com.android.library") }\n', "shared/src/Lib.kt": "class Lib",
             "appleApp/appleApp.xcodeproj/project.pbxproj": '{ productType = "com.apple.product-type.application"; }\n'}
    root = tmp_path / "Sample"
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    if given == "zip":
        root = zipped(tmp_path / "Sample.zip", {f"Sample/{n}": v for n, v in files.items()})
    code, out = migrate(root)
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert source_platform.recorded(m) == "ios" and record["module"] == "appleApp/appleApp.xcodeproj"
    assert (m.work / "source/gradlew").is_file() and (m.work / "source/shared/src/Lib.kt").is_file()


def test_ios_folder_inside_an_android_project_copies_the_gradle_root(tmp_path, monkeypatch, capsys):
    """Kmp/iosApp: Xcode's build phase runs ../gradlew for the shared Kotlin code, so the Gradle root is migrated."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    root = _kmp(tmp_path / "Kmp")
    code, out = migrate(root / "iosApp")
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert (record["project"], record["module"]) == (str(root), "iosApp/iosApp.xcodeproj")
    assert (m.work / "source/settings.gradle").is_file() and (m.work / "source/app/src/main/java/Main.kt").is_file()


SDK = "// !$*UTF8*$!\n{ productType = \"com.apple.product-type.framework\"; }\n"
LIBRARY = '// swift-tools-version:5.9\nlet package = Package(name: "Sdk", products: [.library(name: "Sdk", targets: ["Sdk"])])\n'


@pytest.mark.parametrize("given, sdk, text, include", [
    ("app", "app/vendor/VendorSDK.xcodeproj/project.pbxproj", "{}\n", None),
    ("app", "app/VendorSDK.xcodeproj/project.pbxproj", "{}\n", None),
    ("app", "app/VendorSDK.xcodeproj/project.pbxproj", "{}\n",
     "include ':app'\nproject(':app').projectDir = new File(rootDir, 'modules/../app')\n"),
    ("shared", "shared/vendor/SDK.xcodeproj/project.pbxproj", "{}\n", "include ':app', ':shared'\n"),
    ("app/vendor", "app/vendor/SDK.xcodeproj/project.pbxproj", SDK, None),
    (".", "VendorSDK.xcodeproj/project.pbxproj", SDK, None),
    (".", "Package.swift", LIBRARY, None),
    pytest.param("AppLink", "app/vendor/VendorSDK.xcodeproj/project.pbxproj", "{}\n", None,
                 marks=pytest.mark.symlinks),  # a link to app/: skipped where this account can't make links
])
def test_android_module_holding_an_xcode_project_takes_android(tmp_path, monkeypatch, capsys, given, sdk, text,
                                                               include):
    """Pointing at an Android module holding an Xcode project migrates the Android app without a question."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    from harmonify.ios import project as ios_project
    monkeypatch.setattr(ios_project, "read", lambda root, marker, device="simulator": pytest.fail(f"took {marker}"))
    root = project(tmp_path / "Cool")
    if include:  # the module's folder spelt another way: the same folder; or a library module
        (root / "settings.gradle").write_text(include)
        (root / "modules").mkdir()
        (root / "shared").mkdir()
        (root / "shared/build.gradle").write_text("apply plugin: 'com.android.library'\n")
    (root / sdk).parent.mkdir(parents=True, exist_ok=True)
    (root / sdk).write_text(text)
    if given == "AppLink":
        (root / given).symlink_to(root / "app", target_is_directory=True)
    code, out = migrate(root / given)
    assert code == 0 and not any("holds an Android app and an iOS app" in q for q in migrate.asked), out
    [(m, record)] = migrate.runs
    assert record["project"] == str(root)


def test_ios_folder_inside_an_android_project_off_apple_silicon(tmp_path, monkeypatch, capsys):
    """Where iOS apps can't migrate, an iOS folder inside an Android project walks up to it."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: False)
    root = _kmp(tmp_path / "Kmp")
    code, out = migrate(root / "iosApp")
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert record["project"] == str(root)


def test_zip_with_several_ios_apps(tmp_path, monkeypatch, capsys):
    """A zip can't be pointed into: unpack it yourself, as for several Android projects."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    code, out = migrate(zipped(tmp_path / "Apps.zip", {"Apps/a/A.xcodeproj/project.pbxproj": "{}\n",
                                                       "Apps/b/B.xcodeproj/project.pbxproj": "{}\n"}))
    assert code == 1 and migrate.runs == [], out
    assert "Apps.zip holds several iOS apps: a, b. Unpack it yourself and give one of them." in out, out


def test_an_app_this_mac_isnt_set_up_for_is_refused(tmp_path, monkeypatch, capsys):
    """A Mac set up for one kind refuses the other kind's app, new or continued, before the variant question."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    flavors = "productFlavors { free { applicationIdSuffix '.free' }\npaid { } }"
    root = project(tmp_path / "Cool", flavors=flavors)
    assert migrate(root)[0] == 0  # made while set up for both
    [(m, record)] = migrate.runs
    monkeypatch.setattr(config, "source_apps", lambda: "ios")
    migrate.asked.clear()
    other = project(tmp_path / "Other", app_id="com.example.other", flavors=flavors)
    for given, path in (((other,), other), ((root,), root), ((m.name,), m.folder), ((root, "--continue"), root)):
        if given == (root, "--continue"):  # finished: nothing to go on with either
            records.append(m, "run-start", sync=True)
            records.append(m, "run-end", sync=True, reason="done", n=1)
        code, out = migrate(*given)
        assert code == 1 and len(migrate.runs) == 1, out
        assert t("migrate.not_set_up.android", path=path) in out, out
    assert t("migrate.pick") not in migrate.asked
    monkeypatch.setattr(config, "source_apps", lambda: "android")
    ios = tmp_path / "Weather"
    (ios / "Weather.xcodeproj").mkdir(parents=True)
    (ios / "Weather.xcodeproj/project.pbxproj").write_text("{}\n")
    code, out = migrate(ios)
    assert code == 1 and len(migrate.runs) == 1 and t("migrate.not_set_up.ios", path=ios / "Weather.xcodeproj") in out, out
    assert "harmonify config source_apps both" in t("migrate.not_set_up.ios", path=ios)


@pytest.mark.parametrize("apps", ["android", "ios"])
def test_both_apps_on_a_mac_set_up_for_one_kind_grey_out_the_other(tmp_path, monkeypatch, capsys, apps):
    """On a Mac set up for one kind, a both-apps folder asks which with the other grey; the set-up kind answers."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    monkeypatch.setattr(config, "source_apps", lambda: apps)
    menus = {}
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.setdefault(title, (
        options[k["default"]], [options[i] for i in k.get("disabled", ())], k.get("note"))) and k["default"])
    ios = []

    def read(root, marker, device="simulator"):  # the iOS app taken: Xcode would read it next
        ios.append(marker)
        raise config.ConfigError("read")

    from harmonify.ios import project as ios_project
    monkeypatch.setattr(ios_project, "read", read)
    root = _kmp(tmp_path / "Kmp")
    code, out = migrate(root)
    android_row, ios_row = "The Android app (./)", "The iOS app (iosApp/iosApp.xcodeproj)"
    note = t(f"migrate.which_app_ios.only_{apps}")  # why the other is grey, and how to change it
    assert menus[_which(root)] == ((android_row, [ios_row], note) if apps == "android" else
                                   (ios_row, [android_row], note)), menus
    assert "but this Mac is set up for" not in out, out
    assert (len(migrate.runs), ios) == ((1, []) if apps == "android" else (0, [root / "iosApp/iosApp.xcodeproj"]))


@pytest.mark.parametrize("given", ["name", "folder", "zip", "moved, with --apk"])
def test_a_continue_with_only_its_finish_left_is_not_refused(tmp_path, monkeypatch, capsys, given):
    """A migration with only its finish left continues on a Mac now set up for the other kind; a new one is refused."""
    from harmonify.migration import endings, finish
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    apk = ("--apk", Path(__file__).parent / "fixtures/minimal.apk") if given.endswith("--apk") else ()
    flavors = "productFlavors { free { applicationIdSuffix '.free' }\npaid { } }"
    root = source = project(tmp_path / "Cool", flavors="" if apk else flavors)  # one variant: the APK's, unasked
    if apk:
        gradle = root / "app/build.gradle"
        gradle.write_text(gradle.read_text().replace("'com.example.cool'", "computedAppId()"))
    if given == "zip":
        source = zipped(tmp_path / "Cool.zip", {f"Cool/{p.relative_to(root).as_posix()}": p.read_text()
                                                for p in root.rglob("*") if p.is_file()})
        migrate.answer = True
    with monkeypatch.context() as patch:  # the paid variant: the last row
        patch.setattr(terminal, "menu", lambda title, options, **k: len(options) - 1)
        assert migrate(source, *apk)[0] == 0
    [(m, record)] = migrate.runs
    assert apk or record["variant"] == "paidDebug", record
    records.append(m, "final-build", ok=True, after="done", snapshot=endings.project_snapshot(m.work / "migrated"))
    assert finish.pending(m) == finish.Pending("install", "done")
    monkeypatch.setattr(config, "source_apps", lambda: "ios")
    if apk:
        source = source.rename(tmp_path / "Moved")
    code, out = migrate(*((m.name,) if given == "name" else (source, "--continue")), *apk)
    assert code == 0 and len(migrate.runs) == 2 and "set up for iOS apps only" not in out, out
    code, out = migrate(project(tmp_path / "Other", app_id="com.example.other"))
    assert code == 1 and len(migrate.runs) == 2 and "set up for iOS apps only" in out, out


@pytest.mark.parametrize("given", ["name", "folder", "zip"])
def test_an_ios_continue_with_only_its_finish_left_is_not_refused(tmp_path, monkeypatch, capsys, given):
    """An iOS migration with only its install left continues on an Android-only Mac; otherwise it is refused first."""
    from harmonify.ios import project as ios_project
    from harmonify.migration import endings, finish
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = source = _ios_app(monkeypatch, tmp_path)
    if given == "zip":
        (root / "ios/Weather.xcodeproj/project.pbxproj").write_text("{}\n")  # a zip holds no empty folder
        source = zipped(tmp_path / "Weather.zip", {f"Weather/{p.relative_to(root).as_posix()}": p.read_text()
                                                   for p in root.rglob("*") if p.is_file()})
        migrate.answer = True
    assert migrate(source)[0] == 0
    [(m, record)] = migrate.runs
    monkeypatch.setattr(config, "source_apps", lambda: "android")
    read = ios_project.read
    monkeypatch.setattr(ios_project, "read", lambda r, marker, device="simulator": pytest.fail("read before its refusal"))
    for args in ((source,), (source, "--continue")):  # a new one; its rounds left: nothing to go on with here
        code, out = migrate(*args)
        assert code == 1 and len(migrate.runs) == 1 and "set up for Android apps only" in out, out
    records.append(m, "final-build", ok=True, after="done", snapshot=endings.project_snapshot(m.work / "migrated"))
    assert finish.pending(m) == finish.Pending("install", "done")
    if given != "name":  # its finish alone left, but no --continue: a new one, still refused
        code, out = migrate(source)
        assert code == 1 and len(migrate.runs) == 1 and "set up for Android apps only" in out, out
    monkeypatch.setattr(ios_project, "read", read)
    code, out = migrate(*((m.name,) if given == "name" else (source, "--continue")))
    assert code == 0 and len(migrate.runs) == 2 and "set up for Android apps only" not in out, out


@pytest.mark.parametrize("kind, only", [("ios", "android"), ("android", "ios")])
def test_a_folder_holding_both_apps_continues_the_one_whose_finish_alone_is_left(tmp_path, monkeypatch, capsys,
                                                                                 kind, only):
    """On a Mac set up for the other kind, --continue on a both-apps folder goes on with the finish-only migration."""
    from harmonify.migration import endings, finish
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)  # Xcode reads an iOS app as it would
    root = _kmp(tmp_path / "Kmp")
    with monkeypatch.context() as patch:
        patch.setattr(terminal, "menu", lambda title, options, **k: int(kind == "ios") if title == _which(root)
                      else k["default"])
        assert migrate(root)[0] == 0
    [(m, record)] = migrate.runs
    assert (source_platform.recorded(m) or "android") == kind
    records.append(m, "final-build", ok=True, after="done", snapshot=endings.project_snapshot(m.work / "migrated"))
    assert finish.pending(m) == finish.Pending("install", "done")
    monkeypatch.setattr(config, "source_apps", lambda: only)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: pytest.fail(f"asked {title}"))
    code, out = migrate(root, "--continue")
    assert code == 0 and len(migrate.runs) == 2 and migrate.runs[1][0].folder == m.folder, out
