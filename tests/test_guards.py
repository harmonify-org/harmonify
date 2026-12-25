import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from harmonify import config
from harmonify.agent.hmfy import build
from harmonify.toolchain import baseline, hvigor

WARN = ("> hvigor WARN: WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:6:25\n"
        " The 'getBadgeNumber' API is supported since SDK version 22. However, the current compatible SDK version is "
        "6.0.1(21).\n"
        "> hvigor WARN: WARN: ArkTS:WARN File: {app}/oh_modules/.ohpm/@ohos+lottie@2.0.0/oh_modules/@ohos/lottie/src/"
        "main/ets/Lottie.ets:9:3\n"
        " The 'lanes' API is available since SDK version 22. However, the current compatible SDK version is 6.0.1(21).\n"
        "> hvigor WARN: WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:7:5\n"
        " Function may throw exceptions. Special handling is required.\n"
        # a kit's function, as the 26 tools print it (HarmonyOS 26.0.1)
        "> hvigor WARN: WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:9:79\n"
        " The 'barFloatingStyle' API is supported since SDK version 6.1.0(23). However, the current compatible SDK "
        "version is 6.0.1(21).\n")


@pytest.fixture
def app(tmp_path, monkeypatch):
    jdk, sdk, app = (tmp_path / n for n in ("jdk", "sdk", "app"))
    for d in (jdk, sdk, app / "entry/src/main/ets/pages", app / "oh_modules"):
        d.mkdir(parents=True)
    (config.config_dir() / "config.json").write_text(json.dumps({"java_home": str(jdk), "harmonyos_tools_dir": str(sdk)}))
    monkeypatch.setattr(build, "APP", app)
    return app


def fake_hvigor(monkeypatch, app, out="", min_api=60001021, mark=True, strict=True, libs=(), readable=True):
    def sh(argv, timeout=120, **kw):
        if Path(argv[0]).stem == "hvigorw":  # hvigorw.bat on Windows
            assert "--no-incremental" in argv
            if strict:
                assert "strict_guards.js" in kw["env"]["NODE_OPTIONS"]
            else:
                assert "strict_guards.js" not in kw["env"].get("NODE_OPTIONS", "")
            if mark:
                Path(kw["env"]["HARMONIFY_GUARD_MARK"]).write_text("patched\n")
            hap = app / "entry/build/default/outputs/default/entry-default-unsigned.hap"
            hap.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(hap, "w") as zf:
                zf.writestr("module.json", json.dumps({"app": {"bundleName": "com.x", "minAPIVersion": min_api}}))
                for lib in libs:
                    zf.writestr(f"libs/{lib}", b"")
            if not readable:
                hap.write_bytes(b"not a zip")
        return subprocess.CompletedProcess(argv, 0, out.format(app=app), "")

    monkeypatch.setattr(hvigor, "sh", sh)


def built(app) -> list[Path]:
    return list(app.glob("entry/build/**/*.hap"))


def test_tools_at_the_minimum_build_without_the_guard_patch(app, monkeypatch, capsys):
    sdk = config.harmonyos_tools_dir()
    (sdk / "sdk/default").mkdir(parents=True)
    (sdk / "sdk/default/sdk-pkg.json").write_text(json.dumps({"data": {"platformVersion": "6.0.1", "apiVersion": "21"}}))
    (app.parent / ".harmonify").mkdir()
    (app.parent / ".harmonify/strict-guards").touch()  # an earlier build with newer tools
    fake_hvigor(monkeypatch, app, strict=False, mark=False)
    build.build()
    out = capsys.readouterr().out
    assert "BUILD OK" in out and "update harmonify" not in out
    assert not (app.parent / ".harmonify/strict-guards").exists()  # a later strict build still empties the cache


def test_newer_use_fails_the_build_and_is_never_installable(app, monkeypatch, capsys):
    fake_hvigor(monkeypatch, app, WARN)
    with pytest.raises(SystemExit):
        build.build()
    out = capsys.readouterr().out
    assert "BUILD FAILED" in out and "BUILD OK" not in out
    assert "entry/src/main/ets/pages/Index.ets:6: 'getBadgeNumber' needs API 22" in out
    assert "the library @ohos/lottie needs API 22" in out  # a library: pick another, not a guard in its code
    assert "Function may throw" not in out  # other warnings don't fail the build
    assert "Index.ets:9: 'barFloatingStyle' needs API 23" in out  # a kit's level is the number in its brackets
    assert "deviceInfo.sdkApiVersion >= N" in out and "apiAvailable" not in out
    assert built(app) == []  # the relay installs the newest unsigned HAP: there is none
    # the 26 tools' own line (HarmonyOS 26.0.1): its version is x.y.z and takes another check
    fake_hvigor(monkeypatch, app, "> hvigor WARN: WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:14:79\n"
                " The 'barFloatingStyle' API is supported since SDK version 26.0.0. However, the current compatible "
                "SDK version is 6.0.1(21).\n")
    with pytest.raises(SystemExit):
        build.build()
    out = capsys.readouterr().out
    assert "Index.ets:14: 'barFloatingStyle' needs API 26.0.0" in out and "deviceInfo.apiAvailable('26.0.0')" in out


def test_a_warning_in_a_form_the_parser_misses_still_fails(app, monkeypatch, capsys):
    fake_hvigor(monkeypatch, app, "WARN: The 'x' API is supported since SDK version 22 (File: a.ets:1:1)\n")
    with pytest.raises(SystemExit):
        build.build()
    assert "update harmonify" in capsys.readouterr().out


def test_check_that_could_not_run_or_was_switched_off_fails(app, monkeypatch, capsys):
    fake_hvigor(monkeypatch, app, mark=False)  # these tools moved the code the preload patches
    with pytest.raises(SystemExit):
        build.build()
    assert "update harmonify" in capsys.readouterr().out
    (app / "entry/src/main/ets/pages/Index.ets").write_text("// @SuppressWarnings compatibility\n")
    fake_hvigor(monkeypatch, app, min_api=60101024)  # compatibleSdkVersion raised to 24 in the build files
    with pytest.raises(SystemExit):
        build.build()
    out = capsys.readouterr().out
    assert "entry/src/main/ets/pages/Index.ets" in out and "@SuppressWarnings / @Available" in out
    assert "lowest version must stay API 21" in out


def test_an_app_with_a_library_for_the_emulator_only_is_never_installable(app, monkeypatch, capsys):
    """Such an app passes every check on an x86_64 emulator and crashes at start on a real phone."""
    both = ["x86_64/libplayer.so", "arm64-v8a/libplayer.so"]  # a dependency's: hvigor packs them whatever abiFilters says
    fake_hvigor(monkeypatch, app, libs=[*both, "x86_64/libentry.so"])
    with pytest.raises(SystemExit):
        build.build()
    out = capsys.readouterr().out
    assert "BUILD FAILED" in out and "libentry.so" in out and "arm64-v8a" in out and "libplayer.so" not in out
    assert built(app) == []
    # a customer's own project only has to compile as it is before the AI starts
    fake_hvigor(monkeypatch, app, libs=["x86_64/libentry.so"], strict=False, mark=False)
    assert hvigor.build(app, held_to=baseline.Baseline(None)).ok
    # a phone's libraries alone, or an old dependency's for a processor nothing here runs, are fine
    for libs in ([*both, "x86_64/libentry.so", "arm64-v8a/libentry.so"], ["arm64-v8a/libentry.so", "armeabi-v7a/libold.so"]):
        fake_hvigor(monkeypatch, app, libs=libs)
        build.build()
        assert "BUILD OK" in capsys.readouterr().out
    fake_hvigor(monkeypatch, app, readable=False)  # refused as any other, never an error of harmonify's own
    with pytest.raises(SystemExit):
        build.build()
    assert "BUILD FAILED" in capsys.readouterr().out and built(app) == []



@pytest.mark.posix  # a link without Windows' developer mode
def test_harmonifys_own_marks_never_follow_a_link_the_agent_planted(app, monkeypatch, capsys, tmp_path):
    """The agent's box writes .harmonify/: a link planted at harmonify's own marks (the strict cache's, ohpm's) is
    replaced, never written through to a file outside."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (app.parent / ".harmonify").mkdir()
    for name in ("strict-guards", "ohpm-installed"):
        os.symlink(outside / name, app.parent / ".harmonify" / name)
    (app / "oh-package.json5").write_text("{}\n")
    os.utime(app / "oh_modules", (0, 0))  # older than the package file: ohpm fetches
    fake_hvigor(monkeypatch, app)
    build.build()
    assert "BUILD OK" in capsys.readouterr().out
    assert list(outside.iterdir()) == []
    assert not (app.parent / ".harmonify/ohpm-installed").is_symlink()
