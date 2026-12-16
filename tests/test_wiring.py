import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify import config, signing
from harmonify.ai import claude_code
from harmonify.agent.hmfy import locks
from harmonify.android import project
from harmonify.migration import agent_loop, endings, layout, records, scaffold
from harmonify.system import env as system_env
from harmonify.system import git

from test_records import shell
from test_rules import rule


def tools_config(tmp_path, **more):
    """A harmonyos_tools_dir in config.json: GOAL.md and the rules need one, and the test machine may have none."""
    data = {"harmonyos_tools_dir": str(tmp_path / "tools"), **more}
    (config.config_dir() / "config.json").write_text(json.dumps(data))


def test_install_without_relay(tmp_path):
    hap = tmp_path / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    hap.parent.mkdir(parents=True)
    hap.write_bytes(b"hap")
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARMONIFY_") or k == "HARMONIFY_CONFIG_DIR"}
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / ".harmonify").mkdir()  # built: the install gets as far as asking harmonify
    (tmp_path / ".harmonify/built-snapshot").write_text(endings.project_snapshot(tmp_path / "migrated"), encoding="utf-8")
    for extra in ({}, {"HARMONIFY_RELAY": "1 x"}):  # no variable; a closed port
        r = subprocess.run([sys.executable, "-I", "-m", "harmonify.agent.hmfy", "install"], cwd=tmp_path,
                           env=env | extra, capture_output=True, text=True, timeout=60)
        assert r.returncode == 1, r.stdout + r.stderr
        assert r.stdout.splitlines()[0] == "INSTALL FAILED" and "harmonify isn't running" in r.stdout, r.stdout


def test_the_round_values_hold_the_token_privately(tmp_path):
    """The round's values, the relay's token among them, are in a private file the agent's rules deny."""
    tools_config(tmp_path)
    work = tmp_path / "data/work"
    work.mkdir(parents=True)
    agent_loop.write_agent_files(work, (4321, "tok_abc", "com.x"), source_device="emulator")
    values = system_env.agent_file(work.parent, "migrate")
    data = json.loads(values.read_text())
    assert os.name == "nt" or stat.S_IMODE(values.stat().st_mode) == 0o600  # Windows: the folder's access list
    assert data["HARMONIFY_RELAY"] == "4321 tok_abc" and data["HARMONIFY_BUNDLE"] == "com.x"
    assert "tok_abc" not in "".join(p.read_text() for p in work.rglob("*") if p.is_file())  # none in the agent's
    agent_loop.write_agent_files(work, source_device="emulator")
    assert "HARMONIFY_RELAY" not in json.loads(values.read_text())


def test_the_agent_runs_hmfy_by_name_and_every_argument_arrives(tmp_path):
    """The round's PATH runs `hmfy` by name as an isolated program, and every argument arrives exactly as written."""
    tools_config(tmp_path)
    work = tmp_path / "work"
    (work / "source").mkdir(parents=True)
    (work / "migrated").mkdir()
    (work / "source/a.kt").write_text('val s = "q"\n')
    agent_loop.write_agent_files(work, source_device="emulator")
    assert not [p for p in work.iterdir() if p.suffix in (".ps1", ".cmd") or p.name == "hmfy"]
    # the customer's PYTHONPATH (a shell startup file Claude Code's snapshot replays) never shadows the tool's modules
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    for name in ("shlex", "json", "logging"):
        (shadow / f"{name}.py").write_text('raise SystemExit("shadowed by the customer\'s PYTHONPATH")\n')
    env = system_env.agent_env(dict(os.environ) | {"PYTHONPATH": str(shadow)}, work.parent, "migrate")

    def hmfy(*args, cwd=work):
        return subprocess.run(shell("hmfy", *args), cwd=cwd, env=env, capture_output=True, text=True,
                              timeout=60)

    r = hmfy("files", "source")
    assert r.returncode == 0 and r.stdout.split() == ["source/a.kt"], r.stdout + r.stderr
    for arg in ("", "--burst", "a,b c", 'a"b'):
        r = hmfy("files", arg)
        assert f"refused: {arg} is not inside " in r.stderr, (arg, r.stdout, r.stderr)
    # from another folder: the round's folders are absolute in its values
    r = hmfy("files", str(work / "source"), cwd=work / "migrated")
    assert r.returncode == 0 and r.stdout.strip().endswith("source/a.kt"), r.stdout + r.stderr
    # a pattern with a double quote, from a file the agent wrote (Windows PowerShell 5.1 would mangle it)
    (work / "screenshots").mkdir()
    (work / "screenshots/p.txt").write_bytes(b'\xef\xbb\xbf"q"\r\n')  # PowerShell 5.1's UTF8: a BOM first
    assert hmfy("grep", "--file", "screenshots/p.txt", "source").stdout == 'source/a.kt:1:val s = "q"\n'
    if os.name != "nt":  # a FIFO the agent made never hangs the tool
        os.mkfifo(work / "screenshots/f")
        assert "not a readable text file" in hmfy("grep", "--file", "screenshots/f").stderr
    assert "not inside" in hmfy("grep", "--file", str(tmp_path / "shadow/json.py")).stderr  # only this folder's files
    if os.name != "nt":  # never through a link on the way, even one that stays inside: a swap after the check can't
        (work / "screenshots/real").mkdir()  # lead outside (a forwarded command reads it outside the sandbox)
        (work / "screenshots/real/p.txt").write_text('"q"')
        os.symlink(work / "screenshots/real", work / "screenshots/l")
        assert "not a readable text file" in hmfy("grep", "--file", "screenshots/l/p.txt", "source").stderr


def test_migrations_dir_refuses_what_claude_code_names_differently(tmp_path, monkeypatch):
    """Migrations folders Claude Code would name differently (over 200 UTF-16 units) are refused, Windows' one too."""
    def accepted(path):
        tools_config(tmp_path, migrations_dir=path)
        monkeypatch.setattr(config, "default_migrations_dir", lambda: Path(path))  # Windows' one place
        try:
            return config.migrations_dir() == Path(path)
        except config.ConfigError:
            return False

    base = str(tmp_path) + "/"
    assert not accepted(base + "a" * (121 - len(base)))
    assert not accepted(base + "x\U0001F600")  # two UTF-16 units, one Python character
    assert accepted(base + "a" * (120 - len(base)))


def test_harmonify_build_takes_a_quoted_pattern_from_a_file_but_never_a_withheld_one(tmp_path):
    """The build-fix agent's quoted grep pattern comes from BUILD-PATTERN.txt, never from a withheld file."""
    copy = tmp_path / "data/build-copy"
    (copy / "app").mkdir(parents=True)
    (copy / "app/build.gradle").write_text('implementation "com.x:y:1"\n')
    (copy / "keystore.properties").write_text("storePassword=s3cret\n")
    (copy / "BUILD-PATTERN.txt").write_bytes(b'\xef\xbb\xbf"com.x\r\n')  # with PowerShell 5.1's BOM
    agent_loop.write_values(copy.parent, "build-fix", {"HARMONIFY_BUILD_COPY": str(copy),
                                                "HARMONIFY_SKIP": json.dumps(["keystore.properties"])})
    env = system_env.agent_env(dict(os.environ), copy.parent, "build-fix")

    def tool(*args):
        return subprocess.run(shell("harmonify-build", *args), cwd=copy, env=env, capture_output=True,
                              text=True, timeout=60)

    assert tool("grep", "--file", "BUILD-PATTERN.txt", "app").stdout == 'app/build.gradle:1:implementation "com.x:y:1"\n'
    assert "harmonify lets you read" in tool("grep", "--file", "keystore.properties").stderr
    assert tool("grep", "-n", "-i", "IMPLEMENTATION", "app").stdout == 'app/build.gradle:1:implementation "com.x:y:1"\n'
    assert tool("grep", "-n", "IMPLEMENTATION", "app").stdout == "no match\n"  # without -i, case counts
    r = tool("grep", "-l", "com.x", "app")
    assert r.returncode == 1 and "-l" in r.stderr and "not inside" not in r.stderr, r


def test_an_ntfs_stream_name_is_refused_on_windows(tmp_path, monkeypatch):
    """`keystore.properties::$DATA` is the withheld file itself on Windows: a `:` past the drive letter is refused."""
    from harmonify.agent.hmfy import search

    monkeypatch.setattr(os, "name", "nt")
    for path in ("keystore.properties::$DATA", str(tmp_path / "x:s")):
        with pytest.raises(SystemExit, match="refused"):
            search._inside(path, tmp_path, read=True)


def test_agent_cannot_read_the_round_values_or_signing(tmp_path, monkeypatch):
    """A Claude round's settings deny the relay token's file, the signing folder and the project's Git history."""
    from harmonify.migration import build_fix

    tools_config(tmp_path)
    monkeypatch.setattr(build_fix, "hidden", lambda m: [])
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.data.mkdir(parents=True)
    for kind in ("migrate", "build-fix"):
        cmd = claude_code.ClaudeCode().command(m, "model", "high", kind)
        deny = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())["permissions"]["deny"]
        assert f"Read({claude_code.rule_glob(system_env.agent_file(m.data, kind).parent)}/**)" in deny, kind
        assert f"Read({rule(signing.signing_dir())}/**)" in deny, kind
        assert f"Read({claude_code.rule_glob(m.history)}/**)" in deny, kind


def test_scaffold_bundle():
    text = (agent_loop.PKG / "templates/harmonyos-app/AppScope/app.json5").read_text()
    out = scaffold.set_bundle(text, "com.x")
    assert out.count('"bundleName": "com.x"') == 1 and "com.example.harmonify" not in out


def _android_project(tmp_path):
    proj = tmp_path / "proj"
    (proj / "app/src").mkdir(parents=True)
    (proj / "settings.gradle").write_text("include ':app'\n")
    (proj / "app/build.gradle").write_text("apply plugin: 'com.android.application'\n"
                                           "android { defaultConfig { applicationId 'com.example.cool' } }\n")
    return proj


def _scaffold(proj, apk=None):
    read = project.read(proj)
    return scaffold.create(read, read.variants[0], apk, "com.x", run={})


# the loop's own _run on a scaffolded migration, through main(): fakes for signing, devices and the session
LOOP = """
import sys, time
from pathlib import Path
from harmonify.agent.hmfy import locks
from harmonify.migration import agent_loop, layout

class Run:
    def __init__(self, work): pass
    def open(self): pass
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
    held = locks.held(m.run_lock)
    (m.sessions / "1.jsonl").write_text("")
    agent_loop._end_session(run, m, 1, time.time(), 0)
    print("held" if held is not None else "free", source)
    return "cap", ""

agent_loop.Run, agent_loop.Relay, agent_loop._session_loop = Run, Relay, loop
agent_loop.hm_serial = agent_loop.hm_lock = lambda *a: "x"
agent_loop.start_servers = lambda *a: None
m, record = layout.open(Path(sys.argv[1]))
agent_loop.run(m, record, type("S", (), {"key_pwd": "fake-key-1", "keystore_pwd": "fake-store-1"})(), "com.x")
"""


def test_scaffold_makes_the_migration_layout(tmp_path, monkeypatch):
    """The agent's folder holds no records or source-device file, and the loop's output lands where the layout says."""
    tools_config(tmp_path, migrations_dir=str(tmp_path / "w"))
    _scaffold(_android_project(tmp_path))
    [folder] = config.migrations_path().iterdir()
    assert re.fullmatch(r"proj_\d{8}-\d{6}", folder.name)
    assert os.name == "nt" or stat.S_IMODE(folder.stat().st_mode) == 0o700  # Windows: the private folder's access list
    m, record = layout.open(folder)
    assert sorted(p.name for p in m.work.iterdir()) == ["GOAL.md", "migrated", "screenshots", "source"]
    assert set(record) == {"format", "id", "app", "created", "harmonify", "project", "app_id", "module", "variant",
                           "source_platform", "language", "source_device", "source_apk", "fingerprint", "app_version", "run", "withheld",
                           "resources"}
    assert (record["app"], record["app_id"], record["module"], record["variant"], record["source_device"],
            record["source_apk"]) == ("proj", "com.example.cool", ":app", "debug", "emulator", False)
    assert json.loads(system_env.agent_file(m.data, "migrate").read_text())["HARMONIFY_SOURCE_DEVICE"] == "emulator"

    env = os.environ | {"HARMONIFY_SOURCE_DEVICE": "standin-android"}  # a check's stand-in device wins
    r = subprocess.run([sys.executable, "-c", LOOP, str(folder)], env=env, capture_output=True, text=True,
                       timeout=60)
    assert r.stdout.split() == ["held", "standin-android"], r.stdout + r.stderr
    assert [(x["type"], x.get("n")) for x in records.read(m)][-2:] == [("round", 1), ("run-end", 1)]
    assert (m.sessions / "1.jsonl").exists() and m.report.is_file()
    assert locks.held(m.run_lock) is None
    logged = [line.split(None, 3)[2:] for line in (m.logs / "harmonify-001.log").read_text().splitlines()]
    # the scaffold, then main(); step 3 first: this project has no Gradle wrapper, so the build falls back
    # notify: the child's notification fails without a session bus (Linux); a Windows toast or a macOS one may log
    # nothing
    toast = {"notify"} if os.name == "nt" or sys.platform == "darwin" else set()
    assert logged[0][0] == "scaffold" and {w[0] for w in logged[1:]} - toast == {"loop", "android-build", "notify"} - toast, logged
    assert {k: v for k, v in layout.open(folder)[1]["android_build"].items() if k in ("outcome", "why")} == \
        {"outcome": "source-only", "why": "no_wrapper"}
    heads = [w[1].split(":")[0] for w in logged[1:]]
    want = ["run start", "model claude-opus-5-5, effort medium, HarmonyOS phone x, source device standin-android",
            "session 1 end", "run end"]
    assert [h for h in heads if h in want] == want, logged


def test_scaffold_source_apk(tmp_path, monkeypatch):
    """The APK is saved private inside the migration; a name taken during the setup leaves no .setup folder."""
    tools_config(tmp_path, migrations_dir=str(tmp_path / "w"))
    proj, apk = _android_project(tmp_path), tmp_path / "a.apk"
    apk.write_bytes(b"x")
    m, record = _scaffold(proj, apk)
    saved = m.records / "original-app.apk"
    assert saved.read_bytes() == b"x" and record["source_apk"] is False
    assert record["format"] == layout.OPEN_FORMAT == 2  # an older version still opens it (only a root .swiftpm app is 3)
    assert os.name == "nt" or stat.S_IMODE(saved.stat().st_mode) == 0o600

    real = scaffold.files.replace

    def taken(src, dst, *r):  # another setup of the same app took the name meanwhile
        if Path(dst).parent == config.migrations_path():
            raise FileExistsError(dst)
        return real(src, dst, *r)

    monkeypatch.setattr(scaffold.files, "replace", taken)
    before = set(config.migrations_path().iterdir())
    with pytest.raises(SystemExit) as e:
        _scaffold(proj)
    assert "no free folder name" in str(e.value.code) and set(config.migrations_path().iterdir()) == before  # no .setup


def test_default_projects_in_tmp(tmp_path):
    """A test that sets no migrations_dir never gets the real ~/HarmonifyProjects, checked without writing."""
    tools_config(tmp_path)
    assert config.migrations_dir().is_relative_to(tmp_path)


@pytest.mark.symlinks
def test_scaffold_skips_only_links_leaving_the_project(tmp_path, monkeypatch, capsys):
    tools_config(tmp_path, migrations_dir=str(tmp_path / "w"))
    proj = _android_project(tmp_path)
    outside = tmp_path / "secret"
    outside.mkdir()
    (proj / "inside").symlink_to("app/src")  # stays inside: kept
    (proj / "app/up").symlink_to("../app")  # relative, inside: kept
    (proj / "abs").symlink_to(outside)
    (proj / "app/rel").symlink_to("../../secret")
    (proj / "root").symlink_to("/")
    (proj / "hop").symlink_to("abs")  # a chain that ends outside
    (proj / "gone").symlink_to("../nothing")  # dangling, pointing outside
    # past the file system's top and back into the project: in the copy, still the project (Windows follows none)
    (proj / "past").symlink_to(os.path.join(*[os.pardir] * (len(proj.parts) + 3), *proj.parts[1:], "app"))
    _scaffold(proj)
    [folder] = config.migrations_path().iterdir()
    src = layout.Migration(folder).work / "source"
    try:
        from conftest import links_followable

        kept = ["inside", "app/up"] if links_followable() else []  # else nobody could follow them on this machine
        assert all((src / k).is_symlink() for k in kept)
        gone = ["abs", "app/rel", "root", "hop", "gone", "past"]
        unfollowable = [] if kept else ["inside", "app/up"]
        assert not any((src / g).is_symlink() for g in gone + unfollowable)
        listed = (src.parent / ".harmonify/skipped-links.txt").read_text().splitlines()
        assert sorted(l.split(": ")[1].split(" -> ")[0] for l in listed) == sorted(gone + unfollowable)
    finally:
        scaffold.remove(folder)  # the read-only copy's links stop pytest's own cleanup, piling up in its temp
    out = capsys.readouterr().out
    assert out.count("Skipped a link that points outside the project") == len(gone)
    assert out.count("Skipped a link Windows won't let harmonify follow on this PC") == len(unfollowable)


def test_git_bash_order(tmp_path, monkeypatch):
    """Claude Code on Windows needs Git Bash: the git_dir setting wins, then harmonify's newest Portable Git."""
    from harmonify import toolchain

    for v in ("2.40.0", "2.47.1"):
        (tmp_path / "tools/git" / v / "bin").mkdir(parents=True)
        (tmp_path / "tools/git" / v / "bin/bash.exe").write_text("")
    monkeypatch.setattr(toolchain, "tools_dir", lambda: tmp_path / "tools")
    monkeypatch.setattr(git.sys, "platform", "win32")
    assert git.bash() == tmp_path / "tools/git/2.47.1/bin/bash.exe"
    (tmp_path / "mine/bin").mkdir(parents=True)
    (tmp_path / "mine/bin/bash.exe").write_text("")
    tools_config(tmp_path, git_dir=str(tmp_path / "mine"))
    assert git.bash() == tmp_path / "mine/bin/bash.exe"



def test_grep_finds_the_launchers_git_without_listing_a_folder(tmp_path, monkeypatch):
    """On Windows hmfy grep uses the launcher's HARMONIFY_GIT_DIR as it is, without listing any folder."""
    from pathlib import Path

    root = tmp_path / "tools/git/2.56.0"
    for name in ("bin/bash.exe", "cmd/git.exe"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("")

    def unlistable(self):
        raise PermissionError(13, "listing refused", str(self))

    monkeypatch.setattr(Path, "iterdir", unlistable)
    monkeypatch.setenv(git.GIT_DIR, str(root))
    assert next(git._roots()) != root  # harmonify's own process: a customer-set value never counts
    monkeypatch.setattr(git, "TOOL", True)  # the agent's tool, started by the launcher that named the root
    assert git.program() == root / "cmd/git.exe"

def test_the_agents_output_is_the_same_bytes_on_every_os(tmp_path):
    """Through the agent's shell, arguments and output bytes are the same on every OS, with Chinese and spaces too."""
    tools_config(tmp_path)
    work = tmp_path / "w 中文"
    (work / "source/app").mkdir(parents=True)
    agent_loop.write_agent_files(work, source_device="emulator")
    (work / "source/app/A.kt").write_text('val s = "中文 → ok"\n', encoding="utf-8")
    (work / "migrated").mkdir()

    env = system_env.agent_env(dict(os.environ), work.parent, "migrate")

    def hmfy(*args):
        r = subprocess.run(shell("hmfy", *args), cwd=work, env=env, capture_output=True, timeout=60)
        # not hmfy's: Git Bash's /tmp is the temp folder of the Git Bash that started first, a parallel test's, maybe gone
        r.stderr = r.stderr.removeprefix(b"bash.exe: warning: could not find /tmp, please create!\n")
        return r

    r = hmfy("files", "/sdcard")
    assert r.returncode == 1 and r.stderr.startswith(b"refused: /sdcard is not inside "), r.stderr
    assert hmfy("files", "source").stdout == b"source/app/A.kt\n"
    assert hmfy("grep", "中文 →", "source").stdout == 'source/app/A.kt:1:val s = "中文 → ok"\n'.encode()
    assert hmfy("grep", "o.*k").stdout == 'source/app/A.kt:1:val s = "中文 → ok"\n'.encode()  # a * isn't a file glob
    # a double quote in the pattern (Git for Windows' MSYS grep broke on it when it was on its command line)
    assert hmfy("grep", 'val s = "中文', "source").stdout == 'source/app/A.kt:1:val s = "中文 → ok"\n'.encode()
    r = hmfy("grep", "(", "source")  # grep's own error is said, never "no match"
    assert r.returncode == 1 and r.stderr.startswith(b"hmfy grep: ") and b"no match" not in r.stdout, r
    # GNU grep's names: none for a lone file, each line's for a file beside another root
    assert hmfy("grep", "ok", "source/app/A.kt").stdout == '1:val s = "中文 → ok"\n'.encode()
    assert hmfy("grep", "ok", "source/app/A.kt", "migrated").stdout == 'source/app/A.kt:1:val s = "中文 → ok"\n'.encode()
    # grep's flags as agents type them: -n and -r are what it does anyway, -i is honoured, -- ends them, any
    # other is refused by name, never read as the pattern with the pattern read as a folder
    assert hmfy("grep", "OK", "-i", "source", "-n").stdout == 'source/app/A.kt:1:val s = "中文 → ok"\n'.encode()
    assert hmfy("grep", "-rn", "-i", "OK", "source").stdout == 'source/app/A.kt:1:val s = "中文 → ok"\n'.encode()
    assert hmfy("grep", "--", "-", "source").stdout == b"no match\n"
    assert hmfy("grep", "->", "source").stdout == b"no match\n"  # a pattern starting with -: Kotlin's lambdas
    assert hmfy("grep", "-keep", "source").stdout == b"no match\n"  # k isn't a grep option: a pattern too
    assert hmfy("grep", "-n", "OK", "source").stdout == b"no match\n"  # without -i, case counts
    r = hmfy("grep", "-A3", "ok", "source")
    assert r.returncode == 1 and b"-A" in r.stderr and b"not inside" not in r.stderr, r


@pytest.mark.parametrize("sdk_pinned", [False, True])
def test_boxed_hmfy_files_uses_round_values_without_programdata_discovery(tmp_path, sdk_pinned):
    """Simulate the box denying ProgramData discovery: local files and the pinned SDK need no host config read."""
    work, tools = tmp_path / "work", tmp_path / "sdk-install"
    for folder, name in ((work / "source", "a.kt"), (work / "migrated", "a.ets"),
                         (tools / "sdk/default/openharmony/ets", "api.d.ts")):
        folder.mkdir(parents=True)
        (folder / name).write_text("fixture")
    values = {"HARMONIFY_APP": str(work / "migrated"), "HARMONIFY_CONFIG_DIR": str(tmp_path / "unreadable-config")}
    if sdk_pinned:
        values["HARMONIFY_SDK_HOME"] = str(tools)
    agent_loop.write_values(work.parent, "migrate", values)
    env = system_env.agent_env(dict(os.environ), work.parent, "migrate")
    env.pop("HARMONIFY_SDK_HOME", None)
    code = '''import runpy
from harmonify import config
def refused(*a, **kw):
    raise AssertionError("boxed hmfy attempted ProgramData or host config discovery")
config.windows_root = config.config_path = config._tools_found = refused
runpy.run_module("harmonify.agent.hmfy", run_name="__main__")
'''
    paths = [("source", "source/a.kt"), ("migrated", "migrated/a.ets")]
    if sdk_pinned:
        sdk = tools / "sdk/default/openharmony/ets"
        paths.append((str(sdk), (sdk / "api.d.ts").as_posix()))
    for path, expected in paths:
        r = subprocess.run([sys.executable, "-I", "-c", code, "files", path], cwd=work, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert r.returncode == 0 and r.stdout.strip() == expected, (r.stdout, r.stderr)


def test_cp_never_copies_what_a_link_points_to(tmp_path):
    """hmfy cp never follows or keeps a link the agent planted, and the link's target is untouched."""
    from test_files import _link

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    (tmp_path / "w/migrated/a").mkdir(parents=True)
    (tmp_path / "w/migrated/a/x.ets").write_text("x")
    (tmp_path / "w/source").mkdir()
    _link(outside, tmp_path / "w/migrated/a/j")
    r = subprocess.run([sys.executable, "-I", "-m", "harmonify.agent.hmfy", "cp", "migrated/a", "migrated/b"],
                       cwd=tmp_path / "w", capture_output=True, text=True, timeout=60)
    assert r.stdout == "ok\n", r.stderr
    assert sorted(os.listdir(tmp_path / "w/migrated/b")) == ["x.ets"] and (outside / "secret.txt").exists()


@pytest.mark.windows
def test_powershell_runs_hmfy_whatever_the_execution_policy(tmp_path):
    """`hmfy` is a program, so no PowerShell execution policy blocks it, and it prints UTF-8."""
    import base64

    from harmonify.system import host

    tools_config(tmp_path)
    work = tmp_path / "work"
    (work / "source").mkdir(parents=True)
    (work / "source/a.kt").write_text("")
    agent_loop.write_agent_files(work, (4321, "tok_abc", "com.x\u2019y"), source_device="emulator")
    env = system_env.agent_env(dict(os.environ), work.parent, "migrate")

    def ps(line):
        command = base64.b64encode(line.encode("utf-16-le")).decode()
        return subprocess.run([host.powershell(), "-NoProfile", "-ExecutionPolicy", "Restricted", "-EncodedCommand",
                               command], cwd=work, env=env, capture_output=True, timeout=120)

    for arg, shown in (("--burst", "--burst"), ('"a,b c"', "a,b c"), ('"R&D 100%"', "R&D 100%"),
                       ('"中文 →"', "中文 →"), ("0xFF6200EE", "0xFF6200EE"), ("007", "007")):
        r = ps(f"hmfy files {arg}")
        assert f"refused: {shown} is not inside ".encode() in r.stderr, (arg, r.stdout, r.stderr)
    assert ps("hmfy files source").stdout.replace(b"\r\n", b"\n") == b"source/a.kt\n"


def test_hmfy_grep_and_files_cut_long_output_in_the_middle(tmp_path, monkeypatch, capsys):
    """grep and files share ui's cut: the last matches and files stay, and a line says how many were left out."""
    import subprocess

    from harmonify.agent.hmfy import search

    out = "".join(f"a.ets:{i}:m{i}\n" for i in range(450))
    monkeypatch.setattr(search, "sh", lambda argv, **k: subprocess.CompletedProcess(argv, 0, out, ""))
    monkeypatch.setattr(search, "_readable", lambda d: tmp_path)
    search.grep(["m", "source"])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 401 and lines[-1].endswith("a.ets:449:m449") and lines[300].startswith("... 50 more matches")
    for i in range(2010):
        (tmp_path / f"f{i:04}.ets").touch()
    monkeypatch.chdir(tmp_path)  # files shows paths relative to the work folder
    search.list_files(["source"])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2001 and lines[-1] == "f2009.ets" and lines[1900].startswith("... 10 more files")


def test_the_original_package_is_written_only_after_its_install_on_that_device(tmp_path, monkeypatch):
    """HARMONIFY_SOURCE_PACKAGE names the original only once this run installed it on that device, else ""."""
    tools_config(tmp_path)
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.records.mkdir(parents=True)
    monkeypatch.setattr(agent_loop, "_package", lambda m: "com.x")
    records.append(m, "original-app", installed=True, device="S1")  # an older run's
    records.append(m, "run-start")
    assert agent_loop._source_package(m, "S1") == ""
    records.append(m, "original-app", installed=True, device="S1")
    assert agent_loop._source_package(m, "S1") == "com.x" and agent_loop._source_package(m, "emulator") == ""
    records.append(m, "original-app", installed=False, device="S1", why="other")
    assert agent_loop._source_package(m, "S1") == ""
    m.work.mkdir(parents=True)
    agent_loop.write_agent_files(m.work, source_device="S1")
    assert json.loads(system_env.agent_file(m.data, "migrate").read_text())["HARMONIFY_SOURCE_PACKAGE"] == ""


def test_round_values_name_the_source_platform(tmp_path, monkeypatch):
    """HARMONIFY_SOURCE_PLATFORM is always written, "android" unless the run says iOS, so the environment never wins."""
    tools_config(tmp_path)
    work = tmp_path / "A_20261026-153010" / "harmonify-data" / "work"
    work.mkdir(parents=True)
    monkeypatch.setenv("HARMONIFY_SOURCE_PLATFORM", "ios")
    monkeypatch.setenv("HARMONIFY_WDA_PORT", "8100")
    agent_loop.write_agent_files(work, source_device="emulator")
    assert json.loads(system_env.agent_file(work.parent, "migrate").read_text())["HARMONIFY_SOURCE_PLATFORM"] == "android"
    values = json.loads(system_env.agent_file(work.parent, "migrate").read_text())
    assert values["HARMONIFY_WDA_PORT"] == ""  # Android: none; a value in the environment never wins either
    assert values["HARMONIFY_SIMULATOR_DISPLAY"] == ""
    agent_loop.write_agent_files(work, source_device="emulator", platform="ios", wda_port=8123,
                                 simulator_display="--display=primary")  # the run's, asked once (simulator.display)
    values = json.loads(system_env.agent_file(work.parent, "migrate").read_text())
    assert values["HARMONIFY_SOURCE_PLATFORM"] == "ios" and values["HARMONIFY_WDA_PORT"] == "8123"
    assert values["HARMONIFY_SIMULATOR_DISPLAY"] == "--display=primary"


def test_the_original_package_is_the_bundle_id_on_ios(tmp_path):
    """An iOS record's original app is named by its bundle ID (the record's app_id): there is no APK to read."""
    tools_config(tmp_path)
    m = layout.Migration(tmp_path / "W_20261104-100000")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "app": "W", "created": "2026-11-04T10:00:00Z",
                            "source_platform": "ios", "app_id": "com.example.Weather-Dev"})
    assert agent_loop._package(m) == "com.example.Weather-Dev"
    records.append(m, "run-start")
    records.append(m, "original-app", installed=True, device="AAAAAAAA-0000-0000-0000-000000000001")
    assert agent_loop._source_package(m, "AAAAAAAA-0000-0000-0000-000000000001") == "com.example.Weather-Dev"
