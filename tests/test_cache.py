import json
import os
import time
import uuid
from pathlib import Path

import pytest

from harmonify import cache, cli, config, terminal, toolchain
from harmonify.android import build
from harmonify.cli import migrate
from harmonify.migration import index, layout, records
from harmonify.system import disk, files

from test_index import end, hold

OLD = time.time() - 2 * cache.OLD


def _tool(root, rel, *, sdk=False, java=None):
    p = root / rel
    p.mkdir(parents=True)
    (p / toolchain.COMPLETE).write_text("{}")
    if sdk:
        (p / "source.properties").write_text(f"Pkg.Revision={rel.rsplit('/', 1)[-1]}\n")
    if java:
        (p / "release").write_text(f'JAVA_VERSION="{java}"\n')
    (p / "blob").write_bytes(b"x" * 10000)
    return p


def _migration(top, name, tools, state):
    """A migration using `tools`, left `state`: stopped, done, missing or unavailable (its drive renamed away)."""
    m = layout.Migration(Path(os.path.realpath(top)) / name)
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": uuid.uuid4().hex, "app": name.split("_")[0],
                            "created": "2026-10-24T10:00:00Z", "run": {"tools": [str(p) for p in tools]}})
    index.find(str(m.folder))
    if state == "done":
        records.append(m, "run-start", sync=True)
        records.append(m, "run-end", sync=True, reason="done")
    elif state == "missing":
        files.remove_tree(m.folder)
    elif state == "unavailable":
        top.rename(top.with_name(top.name + "-unplugged"))
    return m


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """A tool folder with harmonify's defaults, tools four migrations use, unused ones, shared caches and leftovers."""
    config.config_dir()
    root = toolchain.tools_dir()
    config.private_dir(root, "tools", own=True)
    t = {
        "java21": _tool(root, "java/temurin-21.0.12+7", java="21.0.12"),
        "java17": _tool(root, "java/temurin-17.0.12+7", java="17.0.12"),
        "ndk": _tool(root, "android-sdk/ndk/27.1", sdk=True),
        "platform": _tool(root, "android-sdk/platforms/android-34", sdk=True),
        "cmake": _tool(root, "android-sdk/cmake/3.22.1", sdk=True),
        "build_tools": _tool(root, "android-sdk/build-tools/34.0.0", sdk=True),
        "adb": _tool(root, "android-sdk/platform-tools", sdk=True),
        "huawei": _tool(root, "harmonyos/6.1.1.280"),
        "huawei_old": _tool(root, "harmonyos/6.0.0.1"),
        "java11": _tool(root, "java/temurin-11.0.25+9", java="11.0.25"),
        "platform35": _tool(root, "android-sdk/platforms/android-35", sdk=True),
    }
    for rel in ("gradle-original/caches/modules-2", "gradle-original/wrapper/dists", "gradle-original/android",
                "gradle-home/caches/modules-2",  # the boxed builds' Gradle home
                "build-home/.hvigor", ".setup-java-1", ".downloads"):
        (root / rel).mkdir(parents=True)
    (root / "gradle-original/caches/modules-2/a.jar").write_bytes(b"j" * 50000)
    os.link(root / "gradle-original/caches/modules-2/a.jar", root / "gradle-original/caches/modules-2/b.jar")
    (root / "gradle-original/android/debug.keystore").write_bytes(b"k")
    (root / "build-home/.warm.lock").write_text("")
    (root / "build-home/.harmonify-warm").write_text("")
    for rel, age in ((".downloads/old.part", OLD), (".downloads/new.part", None), (".setup-java-1", OLD)):
        if not (root / rel).exists():
            (root / rel).write_bytes(b"p")
        if age:
            os.utime(root / rel, (age, age))
    monkeypatch.setattr(config, "java_home", lambda: t["java21"])
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: t["huawei"])
    top, drive = Path(os.path.realpath(config.migrations_dir())), tmp_path / "drive"
    top.mkdir(parents=True)
    t["users"] = {
        # recorded under the tool folder's earlier place: a moved tool folder still protects it
        "stopped": _migration(top, "Notes_20261024-100000", [tmp_path / "old-place/java/temurin-17.0.12+7"],
                              "stopped"),
        "missing": _migration(top, "Mail_20261024-100000", [t["cmake"]], "missing"),
        "done": _migration(top, "Shop_20261024-100000", [t["build_tools"]], "done"),
        "unavailable": _migration(drive, "Away_20261024-100000", [t["platform"]], "unavailable"),
    }
    # the Android build's own downloads join a migration's used tools as it resolves them
    build._use(t["users"]["stopped"], [t["java11"], t["platform35"]])
    t["root"] = root
    return t


def _rows():
    return {(r.kind, r.name): r for r in cache.inventory()}


def test_used_by_every_state(tools, monkeypatch, capsys):
    """A stopped, missing or unplugged migration protects its tools, a finished one doesn't; hard links count once."""
    rows = _rows()
    users = {k: [v.entry.name for v in r.users] for k, r in rows.items()}
    assert users[("java", "temurin-17.0.12+7")] == [tools["users"]["stopped"].name]
    assert users[("java", "temurin-11.0.25+9")] == users[("android-sdk", "platforms/android-35")] == \
        [tools["users"]["stopped"].name]
    assert users[("android-sdk", "cmake/3.22.1")] == [tools["users"]["missing"].name]
    assert users[("android-sdk", "platforms/android-34")] == [tools["users"]["unavailable"].name]
    assert rows[("java", "temurin-21.0.12+7")].default == "java"
    assert rows[("android-sdk", "platform-tools")].default and rows[("harmonyos", "6.1.1.280")].default
    freeable = {k for k, r in rows.items() if r.freeable}
    assert freeable == {("android-sdk", "ndk/27.1"), ("android-sdk", "build-tools/34.0.0"), ("gradle", ""),
                        ("build", ""), ("leftovers", "")}
    root = tools["root"]
    assert set(rows[("leftovers", "")].sizes) == {root / ".setup-java-1", root / ".downloads/old.part"}
    assert root / "gradle-original/android" not in rows[("gradle", "")].sizes
    assert root / "build-home/.warm.lock" not in rows[("build", "")].sizes
    assert next(iter(rows[("build", "")].sizes)) == root / "build-home/.harmonify-warm"  # deleted first
    assert 50000 <= rows[("gradle", "")].size < 2 * 50000  # the hard link counted once, Windows too
    assert rows[("java", "temurin-21.0.12+7")].version == "21.0.12"
    free = sum(r.size for r in rows.values() if r.freeable)
    assert migrate._cache_frees(disk.device(root)) == free  # the low-disk stop's first line
    assert cli.main(["cache"]) == 0
    out = capsys.readouterr().out
    assert "harmonify (HarmonyOS tools)" in out and f"{tools['users']['stopped'].name} (stopped)" in out
    assert "(can't be downloaded again)" in out and "Total" in out


@pytest.mark.symlinks
def test_clean_deletes_exactly_the_plan(tools, tmp_path, monkeypatch, capsys):
    """Clean deletes unused tools, leftovers and caches and keeps everything protected; refused while a run goes."""
    root = tools["root"]
    outside = tmp_path / "outside"
    (outside / "keep").mkdir(parents=True)
    (outside / "keep/f").write_text("kept")
    files.remove_tree(root / "gradle-original/wrapper")
    (root / "gradle-original/wrapper").symlink_to(outside / "keep", True)  # a planned path that is a link
    (root / "build-home/.npm").symlink_to(outside, True)
    record = tools["ndk"] / "a/b/harmonify-data/records"
    record.mkdir(parents=True)
    (record / "migration.json").write_text("{}")
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)

    run = hold(tools["users"]["stopped"].folder, "shared", "run")
    try:
        assert cli.main(["cache", "clean"]) == 1
        assert "A migration is running" in capsys.readouterr().err
        assert tools["build_tools"].is_dir() and (root / ".setup-java-1").is_dir()
    finally:
        end(run)

    assert cli.main(["cache", "clean"]) == 0, capsys.readouterr().err
    assert "Freed" in capsys.readouterr().out
    gone = [tools["build_tools"], root / "gradle-original/caches", root / "gradle-home/caches", root / "build-home/.hvigor",
            root / ".setup-java-1", root / ".downloads/old.part"]
    assert not [p for p in gone if os.path.lexists(p)]
    kept = [tools[k] for k in ("java21", "java17", "java11", "platform", "platform35", "cmake", "adb", "huawei",
                               "huawei_old", "ndk")]
    kept += [root / "gradle-original/android/debug.keystore", root / "build-home/.warm.lock", root / ".downloads/new.part",
             root / "gradle-original/wrapper", root / "build-home/.npm", outside / "keep/f"]
    assert not [p for p in kept if not os.path.lexists(p)]
    assert (outside / "keep/f").read_text() == "kept"
    assert cli.main(["cache", "clean"]) == 0 and "Nothing to free." in capsys.readouterr().out


@pytest.mark.posix  # the tool folder never moves on Windows: test_config's root test has that refusal
def test_move_never_carries_a_marker_into_an_existing_folder(tmp_path, monkeypatch, capsys):
    """Move refuses a folder holding something, never carries a marker into an existing one, and moves back."""
    config.config_dir()
    old = toolchain.tools_dir()
    config.private_dir(old, "tools", own=True)
    java = _tool(old, "java/temurin-21.0.12+7", java="21.0.12")
    data = json.loads((config.config_dir() / "config.json").read_text()) if (
        config.config_dir() / "config.json").exists() else {}
    (config.config_dir() / "config.json").write_text(json.dumps(data | {"java_home": str(java)}))
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    answers = []
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: answers.pop(0))

    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "mine.txt").write_text("x")
    answers.append(True)
    assert cli.main(["config", "tools_dir", str(busy)]) == 1
    assert "isn't empty" in capsys.readouterr().err and java.is_dir() and config.value("tools_dir") == ""

    empty = tmp_path / "empty"
    empty.mkdir()
    answers.append(True)
    assert cli.main(["config", "tools_dir", str(empty)]) == 0, capsys.readouterr().err
    assert (empty / "java/temurin-21.0.12+7/blob").is_file() and not os.path.lexists(java)
    assert files.marked(empty) is None and config.value("java_home") == str(empty / "java/temurin-21.0.12+7")

    devices = {empty: 1}
    monkeypatch.setattr(disk, "device", lambda p: devices.get(p, 2))  # another disk: copied, then deleted
    new = tmp_path / "new/tools"
    answers.append(True)
    assert cli.main(["config", "tools_dir", str(new)]) == 0, capsys.readouterr().err
    assert (new / "java/temurin-21.0.12+7/blob").is_file() and files.marked(new) == "tools"
    assert not os.path.lexists(empty / "java") and toolchain.tools_dir() == new

    answers.append(True)  # back into the folder the tools left: only harmonify's lock file is in it
    assert cli.main(["config", "tools_dir", str(empty)]) == 0, capsys.readouterr().err
    assert (empty / "java/temurin-21.0.12+7/blob").is_file() and files.marked(empty) is None

    answers.append(False)  # No: the setting changes, the tools stay
    assert cli.main(["config", "reset", "tools_dir"]) == 0
    assert toolchain.tools_dir() == config.default_tools_dir() and cache.left_in_place() == [empty]
    assert cli.main(["cache"]) == 0 and f"not in use: {empty}" in capsys.readouterr().out


@pytest.mark.posix  # the tool folder never moves on Windows: test_config's root test has that refusal
def test_move_takes_only_harmonifys_own_items(tmp_path, monkeypatch):
    """Move carries only what harmonify makes in a tool folder set to a user's folder; the user's items stay put."""
    from harmonify.system import trust
    from harmonify.toolchain import android_sdk, hvigor

    monkeypatch.setattr(trust, "_system_roots", lambda: b"")
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    for across in (False, True):
        config.config_dir()
        work = tmp_path / f"work-{across}"
        (work / "thesis").mkdir(parents=True)
        (work / "thesis/ch1.tex").write_text("mine")
        (work / "notes.txt").write_text("mine")
        record = layout.Migration(work / "Notes_20261026-100000").record_file
        record.parent.mkdir(parents=True)
        record.write_text("{}")
        assert cli.main(["config", "tools_dir", str(work)]) == 0
        _tool(work, "java/temurin-21.0.12+7", java="21.0.12")
        _tool(work, "git/2.47.1")
        _tool(work, "harmonyos/6.1.1.280")
        (build.gradle_home() / "caches").mkdir(parents=True)
        (build.gradle_home(boxed=True) / "caches").mkdir(parents=True)
        (android_sdk.own_sdk() / "platforms/android-34").mkdir(parents=True)
        android_sdk.made_home()
        hvigor.make_home(hvigor.home())
        pem = trust._tools_network() / "java-0123456789abcdef.p12"  # java_truststore's, without a JDK
        pem.write_bytes(b"store")
        (work / toolchain.DOWNLOADS).mkdir()
        (work / toolchain.WDA / "16.12.10-local-17C529").mkdir(parents=True)  # WebDriverAgent's build
        for kind in (toolchain.NODE, toolchain.DEVECO_CLI, toolchain.BUNDLETOOL):  # DevEco CLI, its Node.js, bundletool
            (work / kind / "1.0").mkdir(parents=True)
        (work / ".setup-harmonyos-x/sdk").mkdir(parents=True)  # a killed install's: nothing would find it later
        (work / "myjdk").mkdir()  # the user's own Java beside harmonify's items, set as java_home: it stays
        config.update(lambda d: d.update(java_home=str(work / "myjdk")))
        if across:
            monkeypatch.setattr(disk, "device", lambda p: 1 if work in (p, *p.parents) else 2)
        new = tmp_path / f"new-{across}"
        assert cli.main(["config", "tools_dir", str(new)]) == 0
        assert sorted(os.listdir(new)) == sorted([".harmonify-folder", *toolchain.OWN])
        assert (new / pem.relative_to(work)).is_file() and (new / "gradle-original/caches").is_dir()
        assert (work / "thesis/ch1.tex").read_text() == "mine" and (work / "notes.txt").read_text() == "mine"
        assert record.is_file() and not [n for n in toolchain.OWN if os.path.lexists(work / n)]
        assert config.value("java_home") == str(work / "myjdk") and not (work / ".setup-harmonyos-x").exists()
        files.remove_tree(new)  # nothing left to offer moving for the next round


@pytest.mark.posix  # the tool folder never moves on Windows: test_config's root test has that refusal
def test_move_stops_harmonifys_own_servers_first(tmp_path, monkeypatch):
    """An hdc server harmonify started from the old tool folder is told to stop, with that program, before anything
    moves (its file can't be moved on Windows; deleted, the server can't be reached); another adb is left alone."""
    from harmonify.devices import servers

    config.config_dir()
    old = toolchain.tools_dir()
    config.private_dir(old, "tools", own=True)
    hdc = _tool(old, "harmonyos/6.1.1.280") / "hdc"
    said = tmp_path / "said"
    hdc.write_text(f'#!/bin/sh\necho "$0 $1" >> {said}\n')
    hdc.chmod(0o755)
    other = tmp_path / "adb"
    running = {"hdc": servers.Ours(hdc), "adb": servers.Ours(other)}
    monkeypatch.setattr(servers, "server_program", lambda port, name: running[name])
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    assert cli.main(["config", "tools_dir", str(tmp_path / "new")]) == 0
    assert said.read_text() == f"{hdc} kill\n"  # run from the old place: before the move
    assert (tmp_path / "new/harmonyos/6.1.1.280/hdc").is_file()
