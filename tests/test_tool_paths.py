import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify import config
from harmonify.agent.hmfy import android, build, settings
from harmonify.migration import agent_loop
from harmonify.system import box
from harmonify.system import env as system_env
from harmonify.toolchain import hvigor, paths

from test_toolchain import fake_jdk


def test_no_paths_at_import(tmp_path):
    """No phone, no tools and a broken config.json must not stop an import (signing, --serve, test collection)."""
    (tmp_path / "home").mkdir()
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    (cfg / "config.json").write_text("{not json")
    mods = ["harmonify.agent.hmfy." + m for m in ("__main__", "android", "build", "files", "harmonyos", "locks",
                                                  "search", "settings")]
    mods += ["harmonify.migration.relay", "harmonify.migration.agent_loop", "harmonify.migration.scaffold",
             "harmonify.signing"]
    env = {"HOME": str(tmp_path / "home"), "HARMONIFY_CONFIG_DIR": str(cfg), "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, "-I", "-c", "import importlib, sys\nfor m in sys.argv[1:]: importlib.import_module(m)",
                        *mods], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_serial_from_env_then_the_one_connected(monkeypatch):
    targets = {"out": ""}
    calls = []

    def fake_sh(argv, timeout=120, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, targets["out"], "")

    monkeypatch.setattr(settings, "hdc_cmd", lambda: ["/fake/hdc"])
    monkeypatch.setattr(settings, "sh", fake_sh)

    def serial(env="", cfg="", out=""):
        settings.hm_serial.cache_clear()
        monkeypatch.setenv("HARMONIFY_SERIAL", env) if env else monkeypatch.delenv("HARMONIFY_SERIAL", raising=False)
        (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_serial": cfg}))
        targets["out"] = out
        return settings.hm_serial()

    assert serial(env="ENV1", cfg="CFG1", out="HDC1\n") == "ENV1"
    assert calls == []
    assert serial(cfg="CFG1", out="HDC1\n\n") == "HDC1"  # the retired harmonyos_serial is ignored
    assert calls == [["/fake/hdc", "list", "targets"]]
    for out in ("HDC1\nHDC2\n", "[Empty]\n", ""):
        with pytest.raises(SystemExit) as e:
            serial(out=out)
        assert "connect one HarmonyOS phone" in str(e.value.code)
    with pytest.raises(SystemExit):
        serial(env="../x")  # part of a lock file name


def test_build_env_from_config(tmp_path, monkeypatch):
    jdk, sdk, app = (tmp_path / n for n in ("jdk", "sdk", "app"))
    for d in (jdk, sdk, app):
        d.mkdir()
    fake_jdk(jdk, 21)  # a fitting one: the finder skips a set java_home that doesn't fit
    (config.config_dir() / "config.json").write_text(json.dumps({"java_home": str(jdk), "harmonyos_tools_dir": str(sdk)}))
    calls = []

    def fake_sh(argv, timeout=120, **kw):
        calls.append((argv, kw))
        if "HARMONIFY_GUARD_MARK" in kw.get("env", {}):  # as the strict preload does inside hvigor
            Path(kw["env"]["HARMONIFY_GUARD_MARK"]).write_text("patched\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(hvigor, "sh", fake_sh)
    monkeypatch.setattr(build, "APP", app)
    # the folders as they are (on Windows the box's programs see them on drive letters: test_box_windows' letters)
    monkeypatch.setattr(box, "seen", lambda folders: contextlib.nullcontext(box.View()))
    build.build()
    assert [argv[0] for argv, _ in calls] == [str(paths.ohpm(sdk)), str(paths.hvigorw(sdk))]
    for _, kw in calls:
        env = kw["env"]
        assert env["JAVA_HOME"] == str(jdk) and env["PATH"].startswith(f"{jdk / 'bin'}{os.pathsep}")
        assert f"{os.pathsep}{sdk / 'bin'}{os.pathsep}" in env["PATH"]
        assert f"{os.pathsep}{paths.node_dir(sdk)}{os.pathsep}" in env["PATH"]

    calls.clear()
    monkeypatch.setattr(android, "sh", fake_sh)
    monkeypatch.setattr(android, "adb_path", lambda: Path("/fake/adb"))
    monkeypatch.setattr(android, "EMULATOR", False)
    android.adb("devices")
    assert calls and calls[0][1]["env"].get("HOME") == os.environ.get("HOME")  # the user's adb: its key in ~/.android


def test_launcher_exports_serial(tmp_path):
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(tmp_path / "tools")}))
    work = tmp_path / "work"
    work.mkdir()
    agent_loop.write_agent_files(work, (4321, "tok", "com.x"), "SER 1", source_device="emulator")
    values = system_env.agent_file(work.parent, "migrate")
    assert json.loads(values.read_text())["HARMONIFY_SERIAL"] == "SER 1"
    agent_loop.write_agent_files(work, source_device="emulator")
    assert "HARMONIFY_SERIAL" not in json.loads(values.read_text())


def test_hdc_skips_server_query_only_when_our_server_runs(monkeypatch, tmp_path):
    from harmonify.devices import servers

    own = paths.hdc(tmp_path)
    own.parent.mkdir(parents=True)
    own.touch()
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(tmp_path)}))
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Ours(Path("/srv/hdc")))
    assert settings.hdc_cmd() == [str(Path("/srv/hdc")), "-p"]
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Free())
    assert settings.hdc_cmd() == [str(own)]  # -p with no server fails instead of starting one


@pytest.mark.windows
def test_windows_tool_names(tmp_path):
    """A program is the first of .exe, .bat, .cmd beside its POSIX name; none there: the .exe (an error names it)."""
    from harmonify.system import host

    bare = tmp_path / "bin/hvigorw"
    bare.parent.mkdir()
    assert host.tool(bare) == bare.with_name("hvigorw.exe")
    for suffix in (".cmd", ".bat", ".exe"):
        bare.with_name("hvigorw" + suffix).write_bytes(b"")
        assert host.tool(bare) == bare.with_name("hvigorw" + suffix)


@pytest.mark.windows
def test_windows_child_environment_has_one_key_per_name(tmp_path):
    """A Windows child environment holds one key per case-insensitive name, never both Path and PATH."""
    from harmonify.system import env, jobs

    base = env.allowed() | {"Path": "C:\\one", "PATH": "C:\\two", "http_proxy": "http://p.corp:3128"}
    names = [line.partition("=")[0] for line in jobs.run(["cmd", "/c", "set"], 30, env=base).stdout.splitlines()]
    assert len({n.casefold() for n in names}) == len(names) and "PATH" in names and "HTTP_PROXY" in names


def test_windows_path_entries_in_quotes(monkeypatch):
    import ntpath

    from harmonify.system import host

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "pathsep", ";")
    monkeypatch.setattr(os.path, "isabs", ntpath.isabs)
    assert host._path_entries('"C:\\x";"rel";C:\\y') == ["C:\\x", "C:\\y"]
