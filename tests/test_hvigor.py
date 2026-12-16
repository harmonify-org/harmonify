import contextlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from harmonify import config
from harmonify.agent.hmfy import build, guards, harmonyos
from harmonify.toolchain import baseline, huawei, hvigor

ESC = "\x1b"
# recorded hvigor outputs, and what 907981c's `./hmfy build` printed for each ({app}: the app folder)
CASES = {
    "ok": dict(rc=0, version_code=0, out=(
        "> hvigor WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:7:5\n"
        " Function may throw exceptions. Special handling is required.\n"
        "> hvigor WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:9:5\n"
        " Function may throw exceptions. Special handling is required.\n"
        f"> hvigor {ESC}[32mBUILD SUCCESSFUL{ESC}[39m in 5 s 120 ms\n"), code=0, printed=(
        "BUILD OK {posix}/entry/build/default/outputs/default/entry-default-unsigned.hap\n"
        "still the template's: versionCode (AppScope/app.json5); set it to the original app's\n"
        "2 ArkTS warnings, first 3:\n"
        "> hvigor WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:7:5\n"
        "> hvigor WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:9:5\n")),
    "arkts_error": dict(rc=1, out=(
        f"> hvigor {ESC}[91mERROR: Failed :entry:default@CompileArkTS... {ESC}[39m\n"
        f"> hvigor {ESC}[91mERROR: ArkTS Compiler Error\n{ESC}[33m1 ERROR: {ESC}[31m10605008 ArkTS Compiler Error\n"
        "Error Message: Use explicit types instead of \"any\", \"unknown\" (arkts-no-any-unknown) At File: "
        "{app}/entry/src/main/ets/pages/Index.ets:5:7\n\n"
        f"{ESC}[39m\n> hvigor {ESC}[91mERROR: BUILD FAILED in 3 s 2 ms {ESC}[39m\n"), code=1, printed=(
        "BUILD FAILED\n> hvigor ERROR: Failed :entry:default@CompileArkTS... \n> hvigor ERROR: ArkTS Compiler Error\n"
        "1 ERROR: 10605008 ArkTS Compiler Error\nError Message: Use explicit types instead of \"any\", \"unknown\" "
        "(arkts-no-any-unknown) At File: {app}/entry/src/main/ets/pages/Index.ets:5:7\n\n"
        "> hvigor ERROR: BUILD FAILED in 3 s 2 ms \n")),
    "api_warning": dict(rc=0, out=(
        "> hvigor WARN: WARN: ArkTS:WARN File: {app}/entry/src/main/ets/pages/Index.ets:6:25\n"
        " The 'getBadgeNumber' API is supported since SDK version 22. However, the current compatible SDK version is "
        "6.0.1(21).\n"
        "> hvigor WARN: WARN: ArkTS:WARN File: {app}/oh_modules/.ohpm/@ohos+lottie@2.0.0/oh_modules/@ohos/lottie/src/"
        "main/ets/Lottie.ets:9:3\n"
        " The 'lanes' API is available since SDK version 22. However, the current compatible SDK version is 6.0.1(21).\n"
        "> hvigor BUILD SUCCESSFUL in 5 s\n"), code=1, printed=(
        "BUILD FAILED: the app must run on API 21 and up\n"
        "entry/src/main/ets/pages/Index.ets:6: 'getBadgeNumber' needs API 22\n"
        "the library @ohos/lottie needs API 22 ('lanes'): pick a version or library that runs on API 21, or migrate "
        "what the app uses\n"
        "Wrap each newer use in `if (deviceInfo.sdkApiVersion >= N) { … } else { … }` right around it (a UI attribute: "
        "around the component in build(), or inside an AttributeModifier); a try, a helper or an early return doesn't "
        "count (import { deviceInfo } from '@kit.BasicServicesKit'). The if branch keeps the full behaviour; the else "
        "does the same job with API 21 functions, or, if API 21 has no way to do it, leaves that part out and you note "
        "it in JOURNAL.md.\n")),
    "ohpm_failed": dict(rc=0, out="", ohpm=(1, "ohpm ERROR: Fetch package @ohos/lottie failed: 404\n"), code=1,
                        printed="ohpm install failed:\nohpm ERROR: Fetch package @ohos/lottie failed: 404\n\n"),
}


@pytest.mark.parametrize("name", CASES)
def test_the_agents_build_text_is_unchanged(name, tmp_path, monkeypatch, capsys):
    """Every agent reads these lines: the shared build must print them byte for byte as before."""
    case = CASES[name]
    jdk, sdk, app = (tmp_path / n for n in ("jdk", "sdk", "app"))
    for d in (jdk, sdk, app / "entry/src/main/ets/pages", app / "oh_modules", app / "AppScope"):
        d.mkdir(parents=True)
    (app / "AppScope/app.json5").write_text(json.dumps({"app": {"versionCode": case.get("version_code", 3)}}), encoding="utf-8")
    (config.config_dir() / "config.json").write_text(json.dumps({"java_home": str(jdk), "harmonyos_tools_dir": str(sdk)}),
                                                     encoding="utf-8")
    if "ohpm" in case:  # a dependency added since the last fetch
        (app / "oh-package.json5").write_text("{}", encoding="utf-8")
        os.utime(app / "oh_modules", (0, 0))

    def sh(argv, timeout=120, **kw):
        if Path(argv[0]).stem == "ohpm":  # ohpm.exe on Windows
            rc, out = case.get("ohpm", (0, ""))
            return subprocess.CompletedProcess(argv, rc, out, "")
        Path(kw["env"]["HARMONIFY_GUARD_MARK"]).write_text("patched\n", encoding="utf-8")
        if case["rc"] == 0:
            hap = app / "entry/build/default/outputs/default/entry-default-unsigned.hap"
            hap.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(hap, "w") as zf:
                zf.writestr("module.json", json.dumps({"app": {"minAPIVersion": 60001021}}))
        return subprocess.CompletedProcess(argv, case["rc"], case["out"].replace("{app}", str(app)), "")

    monkeypatch.setattr(hvigor, "sh", sh)
    monkeypatch.setattr(build, "APP", app)
    code = 0
    try:
        build.build()
    except SystemExit as e:
        code = e.code
    # hvigor's own lines as it printed them (backslashes on Windows); harmonify's own paths with / on every OS
    printed = case["printed"].replace("{app}", str(app)).replace("{posix}", app.as_posix())
    assert (code, capsys.readouterr().out) == (case["code"], printed)


def test_an_install_needs_a_build_of_this_very_code(tmp_path, monkeypatch, capsys):
    """The install refuses unless the last build passed on ./migrated as it is now, and sends that hash: never older
    code on the phone than the record names. The stamp is written before anything is printed."""
    app = tmp_path / "work/migrated"
    hap = app / "entry/build/default/outputs/default/entry-default-unsigned.hap"
    hap.parent.mkdir(parents=True)
    hap.write_bytes(b"hap")
    (app / "a.ets").write_text("code", encoding="utf-8")
    monkeypatch.setattr(build, "APP", app)
    monkeypatch.setattr(harmonyos, "APP", app)
    case: dict = {"r": hvigor.Result(True), "write": False}

    def fake_build(path, **kw):
        assert "held" in kw
        if isinstance(case["r"], Exception):
            raise case["r"]
        if case["write"]:
            (app / "oh-package-lock.json5").write_text("{}", encoding="utf-8")
        return case["r"]

    asked: list[dict] = []

    def ask(request, **kw):
        asked.append(kw)
        return True, ""

    monkeypatch.setattr(build.hvigor, "build", fake_build)
    monkeypatch.setattr(harmonyos, "_ask", ask)
    monkeypatch.setattr(harmonyos, "launch", lambda quiet=False: "start ability successfully")

    def install():  # (exit message or None, the hash sent)
        try:
            harmonyos.install([])
        except SystemExit as e:
            return e.code, None
        return None, asked[-1]["built"]

    assert install()[0] == build.STALE  # never built
    case.update(r=hvigor.Result(True), write=True)  # first build: ohpm writes its lock file
    build.build()
    assert capsys.readouterr().out.splitlines()[-1] == build.MOVED  # BUILD OK first, the reason last
    assert install()[0] == build.STALE
    case.update(write=False)  # second build, no edit
    build.build()
    assert capsys.readouterr().out.startswith("BUILD OK")
    assert install() == (None, build.snapshot())  # stamped; the request carries the hash
    (app / "a.ets").write_text("edited", encoding="utf-8")
    assert install()[0] == build.STALE  # edited since the build
    shutil.rmtree(tmp_path / "work/.harmonify")  # ohpm failed in a fresh work folder
    case.update(r=hvigor.Result(False, errors=["error: x"]))
    with pytest.raises(SystemExit):
        build.build()
    n = len(asked)
    assert install()[0] == build.FAILED and len(asked) == n  # refused at once, nothing asked
    case.update(r=hvigor.Result(True))
    with monkeypatch.context() as mp, pytest.raises(BrokenPipeError):  # `| head -1` closed the pipe
        mp.setattr("builtins.print", lambda *a, **k: (_ for _ in ()).throw(BrokenPipeError()))
        build.build()
    assert install() == (None, build.snapshot())  # the stamp was written before printing
    case.update(r=RuntimeError("hvigor crashed"))  # a build that raises leaves no stamp behind
    with pytest.raises(RuntimeError):
        build.build()
    assert install()[0] == build.STALE


@pytest.mark.windows
def test_hvigorws_links_into_the_tools_are_made_before_the_box_and_a_link_on_their_way_stops_the_build(tmp_path,
                                                                                                         monkeypatch):
    """A box may make a junction only to a folder it writes: hvigorw's two into the tools are made first, as the box
    sees the folders, and kept when they already name them. A link where they go is never followed."""
    import _winapi

    from harmonify.system import box

    tools, app, home = tmp_path / "tools", tmp_path / "app", tmp_path / "home"
    for name in ("hvigor", "hvigor-ohos-plugin"):
        (tools / "hvigor" / name).mkdir(parents=True)
    app.mkdir()
    home.mkdir()  # build() makes it first (make_home)
    monkeypatch.setattr(hvigor, "home", lambda: home)
    with box.seen((tools, app, home)) as at:
        assert hvigor._wrapper_links(tools, at, app) == ""
        (cache,) = (home / ".hvigor/project_caches").iterdir()
        ohos = cache / "workspace/node_modules/@ohos"
        names = {p.name: os.readlink(p).removeprefix("\\\\?\\") for p in ohos.iterdir() if p.is_junction()}
        assert names == {n: str(at(tools / "hvigor" / n)) for n in ("hvigor", "hvigor-ohos-plugin")}
        made = (ohos / "hvigor").lstat().st_ctime_ns
        assert hvigor._wrapper_links(tools, at, app) == "" and (ohos / "hvigor").lstat().st_ctime_ns == made
    shutil.rmtree(home / ".hvigor")
    (tmp_path / "elsewhere").mkdir()
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(home / ".hvigor"))
    assert "holds a link" in hvigor._wrapper_links(tools, box.View(), app)
    assert os.listdir(tmp_path / "elsewhere") == []


def test_a_hvigor_step_names_what_harmonifys_box_refused_it_and_the_final_build_relays_its_records(tmp_path):
    """ohpm's or hvigor's own error naming a path outside the build's folders names it in the failed build's
    errors; the final build, a process of its own, hands its boxes' records to the run's in its entry."""
    from harmonify.system.box import denials

    script = "print(\"Error: EROFS: read-only file system, open '/opt/hm-x'\"); raise SystemExit(2)"
    r = hvigor.sh([sys.executable, "-c", script], 60, cwd=tmp_path, env={}, rw=(tmp_path,), name="hvigor build")
    assert r.returncode == 2 and r.named == [denials.blocked(["write"]), "said /opt/hm-x"]
    assert hvigor._named(r) == "\n" + denials.blocked(["write"]) + "\n" + denials.NAMED + "said /opt/hm-x"
    got: list[dict] = []
    denials.to(got.append, log=False)
    try:
        entry = {"ok": False, "hap": None, "errors": ["x"], "api": [], "left": [], "warnings": [],
                 "box": [{"box": "hvigor build", "expected": {}, "refused": [{"op": "said", "target": "/opt/hm-x"}]}]}
        assert hvigor.result_of("output\n" + json.dumps(entry), "failed").errors == ["x"]
    finally:
        denials.to(None)
    assert got == entry["box"]


@pytest.mark.parametrize("waits", [True, pytest.param(False, marks=pytest.mark.posix)])
def test_a_build_past_its_time_ends_as_failed_with_all_it_started(tmp_path, monkeypatch, waits):
    """A build past its time ends as failed with all it started, even node children holding the output pipe."""
    import psutil

    from harmonify.system import box

    monkeypatch.setattr(box, "popen", lambda policy, argv, **kw: subprocess.Popen(argv, env=policy.env, cwd=policy.cwd,
                                                                                    **kw))
    if not waits:  # a regressed tree kill must still be seen: then only the child's own end closes the pipe
        monkeypatch.setattr(hvigor, "LEFT", 1)
    started, lived = tmp_path / "started", tmp_path / "lived"
    child = (f"import os, time; open({str(started)!r}, 'w').write(str(os.getpid())); time.sleep(20); "
             f"open({str(lived)!r}, 'w').close()")
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}])" + (
        "; time.sleep(20)" if waits else "")
    try:
        r = hvigor.sh([sys.executable, "-c", parent], 5, cwd=tmp_path, env=dict(os.environ), name="hvigor build")
        assert started.exists()  # the child ran before the limit
        assert r.returncode != 0 and "the build was stopped after 5 s" in r.stdout
        assert not lived.exists()  # back before the child's own end: ended with the tree, or not waited for
    finally:
        with contextlib.suppress(psutil.Error, OSError, ValueError):
            left = psutil.Process(int(started.read_text()))
            if child in left.cmdline():  # still the test's child, never a PID used again
                left.kill()


def test_a_fetch_step_names_the_boxs_proxy_in_ohpms_own_config_then_runs_ohpm(tmp_path, monkeypatch):
    """ohpm blanks HTTPS_PROXY for its .har downloads: the fetch step first writes the box's proxy into ohpm's own
    config in the build home, then runs ohpm, whose exit status is the step's (POSIX: one shell line, no Python start
    in the box; Windows: Python)."""
    from harmonify.system import box
    from harmonify.toolchain import hvigor

    def fetch_box(policy, argv, *, start=subprocess.Popen, **kw):  # the proxy a real fetch box gives its child
        env = dict(policy.env) | {"HTTPS_PROXY": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:2"}
        return start(argv, env=env, cwd=policy.cwd, **kw)

    monkeypatch.setattr(box, "popen", fetch_box)
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()} | {"HOME": str(tmp_path),
                                                                               "USERPROFILE": str(tmp_path)}
    r = hvigor.sh([sys.executable, "-c", "print('ran'); raise SystemExit(3)"], 60, cwd=tmp_path, env=env,
                  net=("ohpm.openharmony.cn",))
    assert r.returncode == 3 and "ran" in r.stdout
    assert (tmp_path / ".ohpm/.ohpmrc").read_text() == "https_proxy=http://127.0.0.1:1\nhttp_proxy=http://127.0.0.1:2\n"


def test_a_migration_into_the_customers_project_is_held_to_that_projects_own_build_files_and_lowest_api(tmp_path):
    """The template's API 21 and pinned files hold every other build; the customer's project keeps the level
    its first build named and its own hvigor-config.json5, and gets the template's .ohpmrc, having none."""
    for default in (baseline.read(None), baseline.read(tmp_path / "no-baseline")):
        assert default.min_api == 21
        for rel in (".ohpmrc", "hvigor/hvigor-config.json5"):
            assert default.file(rel) == (huawei.TEMPLATE / rel).read_bytes()
    theirs = b'{ "modelVersion": "5.0.0", /* theirs */ }\r\n'
    data, project, app = tmp_path / "harmonify-data", tmp_path / "Notes", tmp_path / "w/migrated"
    for root in (project, app):
        (root / "hvigor").mkdir(parents=True)
    (project / "hvigor/hvigor-config.json5").write_bytes(theirs)
    baseline.keep(data, project)
    baseline.learned(data, 12)
    held = baseline.read(data)
    assert held.min_api == 12 and held.file("hvigor/hvigor-config.json5") == theirs
    assert held.file(".ohpmrc") == (huawei.TEMPLATE / ".ohpmrc").read_bytes()
    (app / "hvigor/hvigor-config.json5").write_text('{"dependencies": {"another-plugin": "1.0.0"}}', encoding="utf-8")
    (app / ".ohpmrc").write_text("registry=https://elsewhere.example/\n", encoding="utf-8")
    hvigor.restore(app, held)
    assert (app / "hvigor/hvigor-config.json5").read_bytes() == theirs
    assert (app / ".ohpmrc").read_bytes() == (huawei.TEMPLATE / ".ohpmrc").read_bytes()


@pytest.mark.parametrize("tools_api, lowest, stopped", [(21, 17, False), (21, 21, False), (24, 17, True)])
def test_the_oldest_tools_build_an_app_below_their_api_without_the_guard_patch(tools_api, lowest, stopped, tmp_path,
                                                                             monkeypatch):
    """API 21 tools have no compiler code to patch, so a customer's own app at API 17 must
    still build with them; newer tools whose patch didn't take hold still stop the build."""
    jdk, sdk, app = (tmp_path / n for n in ("jdk", "sdk", "w/migrated"))
    for d in (jdk, sdk / "sdk/default", app / "entry", app / "oh_modules"):
        d.mkdir(parents=True)
    (sdk / "sdk/default/sdk-pkg.json").write_text(json.dumps({"data": {"apiVersion": str(tools_api)}}), encoding="utf-8")

    def sh(argv, timeout=120, **kw):  # a compiler the patch never reaches: it compiles, and leaves no mark
        hap = app / "entry/build/default/outputs/default/entry-default-unsigned.hap"
        hap.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(hap, "w") as zf:
            zf.writestr("module.json", json.dumps({"app": {"minAPIVersion": 50000000 + lowest}}))
        return subprocess.CompletedProcess(argv, 0, "> hvigor BUILD SUCCESSFUL in 5 s\n", "")

    monkeypatch.setattr(hvigor, "sh", sh)
    r = hvigor.build(app, tools=sdk, jdk=jdk, held_to=baseline.Baseline(lowest, tmp_path / "no-pinned"))
    assert (r.ok, guards.UPDATE in r.api) == (not stopped, stopped)
