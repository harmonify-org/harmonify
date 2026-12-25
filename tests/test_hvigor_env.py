import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from harmonify import config, doctor, toolchain
from harmonify.cli import migrate as migrate_cli
from harmonify.messages import t
from harmonify.system import network
from harmonify.toolchain import huawei, hvigor, unpack

from test_huawei import tools_members
from test_toolchain import fake_jdk, zipbytes


def test_build_env_keeps_hvigor_ohpm_npm_and_pnpm_in_the_tool_folder(tmp_path, monkeypatch):
    """The user's ~/.hvigor, ~/.ohpm and npm/pnpm caches are never written, and a user's own redirect never wins;
    Codex's proxy variables in `base` stay."""
    tools, jdk = tmp_path / "tools", fake_jdk(tmp_path / "jdk", 21)
    folder = toolchain.tools_dir()
    base = {"PATH": "/usr/bin", "HOME": "/home/u", "HTTPS_PROXY": "http://127.0.0.1:3128", "NODE_EXTRA_CA_CERTS": "/c",
            "HVIGOR_USER_HOME": "/home/u/.hvigor", "npm_config_cache": "/home/u/.npm", "npm_config_userconfig": "/u"}
    # Windows: pnpm's cache and state under %LOCALAPPDATA% and npm's settings under %APPDATA% move as well
    for platform, home_vars in (("linux", ("HOME",)), ("win32", ("USERPROFILE", "APPDATA", "LOCALAPPDATA"))):
        monkeypatch.setattr(sys, "platform", platform)
        env = hvigor.env(tools, base | {"APPDATA": "C:/u/AppData/Roaming"}, jdk=jdk)
        assert {env[v] for v in home_vars} == {str(folder / "build-home")}
        assert {env[k] for k in hvigor.OWN} == {str(folder / "build-home" / n) for n in (".hvigor", ".npm", ".pnpm-store")}
        assert "npm_config_userconfig" not in env  # nor any other npm setting of the user's
        assert env["HTTPS_PROXY"] == base["HTTPS_PROXY"] and env["NODE_EXTRA_CA_CERTS"] == "/c"
        assert not {k for k in env if "proxy" in k.lower()} - {"HTTPS_PROXY"}  # no proxy login added
        # DevEco Studio's own hvigorw never sets the SDK's folder (its IDE does), and the user's value never wins
        assert hvigor.env(tools, base | {"DEVECO_SDK_HOME": "/x"}, jdk=jdk)["DEVECO_SDK_HOME"] == str(tools / "sdk")
    monkeypatch.setattr(sys, "platform", "linux")

    # the agent's build: the user's own redirects in harmonify's environment never reach ohpm or hvigor
    monkeypatch.setenv("HVIGOR_USER_HOME", "/home/u/.hvigor")
    monkeypatch.setenv("npm_config_cache", "/home/u/.npm")
    app = tmp_path / "w/migrated"
    (app / "entry").mkdir(parents=True)
    seen = []

    def sh(argv, timeout=120, **kw):
        seen.append(kw["env"])
        return subprocess.CompletedProcess(argv, 1, "ERROR: x", "")

    monkeypatch.setattr(hvigor, "sh", sh)
    assert not hvigor.build(app, tools=tools, jdk=jdk).ok
    assert seen and all(e["HVIGOR_USER_HOME"] == str(folder / "build-home/.hvigor") and e["HOME"] ==
                        str(folder / "build-home") and e["npm_config_cache"] == str(folder / "build-home/.npm")
                        for e in seen)


@pytest.fixture
def tools(tmp_path):
    """A tools folder that passes huawei.check (stand-in node, npm a link), and a fitting Java, both configured."""
    z = tmp_path / "t.zip"
    z.write_bytes(zipbytes(tools_members()))
    unpack.unzip(z, tmp_path / "t")
    root = tmp_path / "t/command-line-tools"
    jdk = fake_jdk(tmp_path / "jdk", 21)
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(root),
                                                                 "java_home": str(jdk)}), encoding="utf-8")
    assert huawei.check(huawei.tools(root)) == []
    return root


def test_a_killed_warm_up_leaves_no_marker_and_runs_again(tools, monkeypatch, capsys):
    """A warm-up killed after npm started leaves a pnpm folder that looks present: only a finished build may write the
    marker, or every later fresh build fails on a half-installed pnpm."""
    builds, envs = [], []
    monkeypatch.setattr(huawei, "KNOWN", {})  # doctor's lines below: no older-than-latest warning for the 6.1.1 fake
    monkeypatch.setattr(network, "tool_env", lambda: {"HTTPS_PROXY": "http://u:p@proxy.test:3128",
                                                      "NODE_EXTRA_CA_CERTS": "/trust.pem"})
    monkeypatch.setenv("https_proxy", "http://lower.test:1")  # breaks ohpm: never passed on

    def sh(argv, timeout=120, **kw):
        builds.append(argv[0])
        envs.append(kw)
        if Path(argv[0]).stem == "hvigorw" and len(builds) <= 2:  # the first warm-up dies mid-build
            return subprocess.CompletedProcess(argv, 137, "ERROR: killed while installing pnpm", "")
        if Path(argv[0]).stem == "hvigorw":
            Path(kw["env"]["HARMONIFY_GUARD_MARK"]).write_text("patched\n", encoding="utf-8")
            hap = Path(kw["cwd"]) / "entry/build/default/outputs/default/entry-default-unsigned.hap"
            hap.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(hap, "w") as zf:
                zf.writestr("module.json", json.dumps({"app": {"minAPIVersion": 60001021}}))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(hvigor, "sh", sh)
    monkeypatch.setattr(network, "reachable", lambda url: True)
    ai = "claude"
    with pytest.raises(SystemExit):
        migrate_cli._warm_up(ai)
    err = capsys.readouterr().err
    assert "killed while installing pnpm" in err and all(url in err for url in huawei.DOWNLOAD_SITES.values())
    home = toolchain.tools_dir() / "build-home"
    assert not (home / huawei.MARKER).exists() and not list(home.glob(".warmup-*"))
    assert [line.mark for line in doctor._tools()] == ["ok", "warn"]

    migrate_cli._warm_up(ai)  # the next start warms again
    assert t("huawei.warming") in capsys.readouterr().out
    assert json.loads((home / huawei.MARKER).read_text(encoding="utf-8")) == {"root": str(tools), "version": "6.1.1.280"}
    assert [line.mark for line in doctor._tools()] == ["ok", "ok"]
    # the warm-up's build box: harmonify's certificates and the build box's own proxy, never the customer's
    # (its login) nor a lowercase one; both steps may reach npm too (a fresh build home installs pnpm), and no more
    assert all(kw["env"]["NODE_EXTRA_CA_CERTS"] == "/trust.pem" and kw["net"] == hvigor.WARM_HOSTS
               and not {"HTTPS_PROXY", "https_proxy"} & set(kw["env"]) for kw in envs)
    n = len(builds)
    migrate_cli._warm_up(ai)
    assert len(builds) == n  # warmed: nothing runs


def test_no_fitting_java_skips_the_warm_up(tools, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # no ~/jdk-21 of this computer
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(tools),
                                                                 "java_home": str(fake_jdk(tools.parent / "j11", 11))}),
                                                    encoding="utf-8")
    monkeypatch.setattr(huawei, "warm", lambda *a: pytest.fail("warmed without a fitting Java"))
    migrate_cli._warm_up("claude")
    assert any(line.mark == "fail" for line in doctor._java())


def test_two_warm_ups_at_once_never_delete_each_others_build(tools, monkeypatch):
    """Two migrates can reach step 6b together: the second must wait for the first warm-up and then skip it, never
    sweep the first one's live template copy (which fails it with a "download the zip again" text)."""
    started, release, folders, second = threading.Event(), threading.Event(), [], []

    def sh(argv, timeout=120, **kw):
        if threading.current_thread() is not first:
            second.append(argv[0])
        if Path(argv[0]).stem == "hvigorw":
            folders.append(Path(kw["cwd"]).parent)
            started.set()
            release.wait(30)
            Path(kw["env"]["HARMONIFY_GUARD_MARK"]).write_text("patched\n", encoding="utf-8")
            hap = Path(kw["cwd"]) / "entry/build/default/outputs/default/entry-default-unsigned.hap"
            hap.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(hap, "w") as zf:
                zf.writestr("module.json", json.dumps({"app": {"minAPIVersion": 60001021}}))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(hvigor, "sh", sh)
    tl, b = huawei.tools(tools), migrate_cli.ai_backend.get("claude")
    errors = []

    def warm():
        try:
            huawei.warm(tl, b)
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)

    first = threading.Thread(target=warm)
    first.start()
    assert started.wait(30)
    other = threading.Thread(target=warm)
    other.start()
    time.sleep(1.5)  # the second is waiting on the warm lock now
    assert folders[0].is_dir() and other.is_alive()  # the first's build folder is untouched
    release.set()
    first.join(30)
    other.join(30)
    assert not errors and second == [] and huawei.warmed(tl, b)  # the second built nothing


def test_a_failed_warm_up_says_download_the_zip_again_only_when_the_tools_failed(tools, monkeypatch):
    """DevEco Studio's tools came with the IDE: no zip was ever installed to download "again". A build harmonify's
    sandbox refused says so instead, with what it refused: other tools wouldn't build there either."""
    from harmonify.system.box import denials

    def ohpm_home(kw):  # where ohpm writes first: the box's own home, as the box sees it
        return str(Path(kw["env"]["USERPROFILE" if sys.platform == "win32" else "HOME"]) / ".ohpm")

    def a_tool(kw):  # one of the tools' own programs, which the box only reads (a damaged install can't run it)
        return str(tools / "sdk" / "default" / "openharmony" / "toolchains" / "restool.exe")

    def warm(kind: str, step: str, refused=None, root: Path = tools) -> huawei.WarmFailed:
        def sh(argv, timeout=120, **kw):
            if Path(argv[0]).stem != step:
                return subprocess.CompletedProcess(argv, 0, "", "")
            r = subprocess.CompletedProcess(argv, 1, "ERROR: x", "")
            # what the box refused this step, as hvigor.sh reports it
            r.named = [denials.blocked(["write"]), f"said {refused(kw)}"] if refused else []
            return r

        monkeypatch.setattr(hvigor, "sh", sh)
        with pytest.raises(huawei.WarmFailed) as e:
            huawei.warm(huawei.Tools(root, kind, "6.1.1.280"), migrate_cli.ai_backend.get("claude"))
        return e.value

    monkeypatch.setattr(network, "reachable", lambda url: True)
    for kind, key in (("clt", "huawei.warm_failed"), ("deveco", "huawei.warm_failed_deveco")):
        assert (e := warm(kind, "ohpm")).key == key and e.detail == "ERROR: x"
    assert warm("clt", "hvigorw", a_tool).key == "huawei.warm_failed"  # the tools' own fault: new tools help
    # tools in a folder with a space: a refusal's path is read up to the space (denials.PATH)
    spaced = shutil.copytree(tools, tools.parent / "my tools", symlinks=True)
    assert warm("clt", "hvigorw", lambda kw: str(spaced).partition(" ")[0], spaced).key == "huawei.warm_failed"
    # tools set as a folder link (harmonify config saves the link as given): node names the tool's real path
    linked = tools.parent / "linked-tools"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(tools), str(linked))  # no privilege needed, and resolve() follows it too
    else:
        linked.symlink_to(tools, target_is_directory=True)
    assert warm("clt", "hvigorw", a_tool, linked).key == "huawei.warm_failed"
    for kind in ("clt", "deveco"):
        for step in ("ohpm", "hvigorw"):
            e = warm(kind, step, ohpm_home)
            assert e.key == "huawei.warm_refused" and ".ohpm" in e.detail, (kind, step, e.key, e.detail)
