"""Step 3, the Android build: a stand-in Gradle records what it was given, so the tests see the command,
the environment and the temporary gradle.properties a real build would get."""

import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify import masking, messages, terminal, toolchain
from harmonify.android import build, repos
from harmonify.migration import layout, scaffold, secrets
from harmonify.migration import git_history
from harmonify.system import box, files
from harmonify.toolchain import android_sdk, gradle_network
from conftest import links_followable
from test_android_sdk import index_xml

IN_TEMP = files.in_temp  # conftest replaces it for every test

FIXTURE_APK = Path(__file__).parent / "fixtures" / "minimal.apk"
APP_ID = "org.harmonify.fixture"
REPO = "https://maven.example.com/releases"
REAL_TOOLS = build._tools  # the setup fixture stands in for it
# the stand-in Gradle: records argv, environment and the temp gradle.properties, prints that file (the log must
# mask it), then fails with a 401 from the private repository or writes the APK, as the next line of `plan` says
GRADLE = f"""#!{sys.executable}
import json, os, shutil, sys
from pathlib import Path
calls = Path(CALLS)
plan = calls / "plan"
steps = plan.read_text().split()
step, rest = (steps[0], steps[1:]) if steps else ("ok", [])
plan.write_text(" ".join(rest))
home = Path(os.environ["GRADLE_USER_HOME"])
props = (home / "gradle.properties").read_text("latin-1") if (home / "gradle.properties").is_file() else None
n = len(list(calls.glob("call-*.json")))
(calls / f"call-{{n}}.json").write_text(json.dumps({{"argv": sys.argv, "env": dict(os.environ), "props": props}}))
print("properties seen:", props)
if step in ("splits", "big"):  # ABI splits: a universal APK 1,000 bytes bigger than each split
    out = Path("app/build/outputs/apk/debug")
    out.mkdir(parents=True, exist_ok=True)
    apk = Path({str(FIXTURE_APK)!r}).read_bytes()
    (out / "app-universal-debug.apk").write_bytes(apk + bytes(1000))
    for abi in ("x86_64", "arm64-v8a") if step == "splits" else ():
        (out / f"app-{{abi}}-debug.apk").write_bytes(apk)
    print("BUILD SUCCESSFUL")
    sys.exit(0)
if step == "notask":
    print("* What went wrong:\\nTask 'assembleDebug' not found in project ':app'.")
    sys.exit(1)
if step == "tasks":
    print("assembleFreeDebug - Assembles main outputs for the freeDebug variant.")
    sys.exit(0)
if step == "401":
    print("> Could not GET '{REPO}/org/x/1.0/x-1.0.pom'. Received status code 401 from server: Unauthorized")
    print("FAILURE: Build failed with an exception.")
    sys.exit(1)
if step == "intel":  # an old Android Gradle plugin's aapt2, on a Mac that can't run Intel programs
    print('> Cannot run program "/Users/u/.gradle/caches/aapt2-3.6.0-osx/aapt2": error=86, Bad CPU type in executable')
    sys.exit(1)
out = Path("app/build/outputs/apk/debug")
out.mkdir(parents=True, exist_ok=True)
shutil.copy({str(FIXTURE_APK)!r}, out / "app-debug.apk")
print("BUILD SUCCESSFUL")
"""


def stand_in(path, text):
    """A stand-in program (Python, from its #! line) that runs by its name on every OS: Windows runs bin\\gradle.bat,
    so a .bat beside it starts the script with this Python."""
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    if os.name == "nt":
        path.with_name(path.name + ".bat").write_text(f'@"{sys.executable}" "%~dp0{path.name}" %*\r\n', encoding="utf-8")


class Run:
    def start(self, name, argv, **popen):
        assert name == "build"
        self.p = subprocess.Popen(argv, **popen)
        return self.p

    def stop(self, name, grace):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A migration whose original/ reads a private repository's login from Gradle properties and an environment
    variable; the user's Gradle home with a setting and a secret-looking value; the stand-in Gradle as the tools."""
    calls = tmp_path / "calls"
    calls.mkdir()
    dist = tmp_path / "dist"
    (dist / "bin").mkdir(parents=True)
    stand_in(dist / "bin" / "gradle", GRADLE.replace("CALLS", repr(str(calls))))
    user_home = tmp_path / "user-gradle"
    user_home.mkdir()
    (user_home / "gradle.properties").write_text("org.gradle.jvmargs=-Xmx2g\nusedSetting=on\nmyApiToken=u53r-t0ken\nApiToken=0ther-t0ken\n",
                                                 encoding="utf-8")
    monkeypatch.setenv("GRADLE_USER_HOME", str(user_home))
    m = layout.Migration(tmp_path / "w" / "Cool")
    for d in (m.original / "app", m.records, m.logs, m.work):
        d.mkdir(parents=True)
    (m.original / "gradle/wrapper").mkdir(parents=True)
    (m.original / "gradle/wrapper/gradle-wrapper.properties").write_text(
        "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.4-bin.zip\n", encoding="utf-8")
    (m.original / "settings.gradle").write_text("include ':app'\n", encoding="utf-8")
    (m.original / "build.gradle").write_text(
        "allprojects { repositories { maven {\n  url '" + REPO + "'\n  credentials {\n"
        "    username = findProperty('repoUser')\n    password = System.getenv('REPO_TOKEN')\n  }\n} } }\n"
        "println findProperty('usedSetting')\n", encoding="utf-8")
    (m.original / "app/build.gradle").write_text(
        'android { compileSdk 34\n buildConfigField "String", "T", "\\"${myApiToken}\\"" }\n', encoding="utf-8")
    (m.original / "gradle/gradle-daemon-jvm.properties").write_text(
        "toolchainUrl.LINUX.X86_64=https\\://api.foojay.io/x\ntoolchainVendor=JETBRAINS\ntoolchainVersion=17\n")
    layout.write_record(m, {"format": 1, "id": "abc", "app": "Cool", "app_id": APP_ID, "module": ":app",
                            "variant": "debug"})
    jdk = tmp_path / "jdk"
    jdk.mkdir()
    tools = build.Tools(dist, jdk, (jdk,), tmp_path / "sdk", "yours", 17)
    monkeypatch.setattr(build, "_tools", lambda s, n: tools)
    monkeypatch.setattr(gradle_network, "prepare", lambda *a: None)
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: True)
    answers = []
    monkeypatch.setattr(terminal, "secret", lambda prompt, **k: answers.pop(0) if answers else "")

    def calls_made():
        return [json.loads((calls / f"call-{i}.json").read_text()) for i in range(len(list(calls.glob("call-*"))))]

    def plan(*steps):
        (calls / "plan").write_text(" ".join(steps))

    return m, plan, answers, calls_made


def _secrets_nowhere(m, call, values):
    text = "".join(p.read_text(errors="replace") for p in m.logs.rglob("*") if p.is_file())
    text += "".join(p.read_text(errors="replace") for p in m.records.rglob("*") if p.is_file() and p.suffix != ".apk")
    for v in values:
        assert not any(v in a for a in call["argv"]), "a secret on Gradle's command line"
        assert v not in text, "a secret in the logs or records"


def test_refused_login_is_asked_then_built_with_no_secret_on_argv_or_in_logs(setup):
    """A 401 asks each login, and the next build gets them with no value on Gradle's command line or in the logs."""
    m, plan, answers, calls_made = setup
    plan("401", "ok")
    answers += ["the-user", "t0ken-from-the-answer"]
    assert build.step3(m, Run(), None) is None
    first, second = calls_made()
    assert first["props"] == "org.gradle.jvmargs=-Xmx2g\nusedSetting=on\nmyApiToken=u53r-t0ken\nApiToken=0ther-t0ken\n"
    assert "repoUser=the-user" in second["props"] and "myApiToken=u53r-t0ken" in second["props"]
    assert second["env"]["REPO_TOKEN"] == "t0ken-from-the-answer" and "REPO_TOKEN" not in first["env"]
    assert second["env"]["JAVA_TOOL_OPTIONS"] == "-Duser.language=en"  # javac's words in the English judge()
    _secrets_nowhere(m, second, ["t0ken-from-the-answer", "u53r-t0ken", "0ther-t0ken"])
    assert not (build.gradle_home() / "gradle.properties").exists()
    assert secrets.get_repositories("abc") == {"repoUser": "the-user", "REPO_TOKEN": "t0ken-from-the-answer"}
    record = layout.open(m.folder)[1]
    assert record["android_build"]["outcome"] == "built" and record["source_apk_built"] is True
    assert (m.records / build.ORIGINAL_APK).read_bytes() == FIXTURE_APK.read_bytes()
    # the daemon's Java by version only: no vendor the found JDKs lack, no download Gradle would make itself
    assert (m.build_copy / "gradle/gradle-daemon-jvm.properties").read_text() == "toolchainVersion=17\n"


def test_unanswered_login_falls_back_then_continue_recopies_and_builds(setup):
    """No answer falls back to source-only; the continue that reopens it copies the project again, asks and builds."""
    m, plan, answers, calls_made = setup
    plan("401")
    build.step3(m, Run(), None)
    record = layout.open(m.folder)[1]
    assert {k: record["android_build"][k] for k in ("outcome", "why", "host")} == \
        {"outcome": "source-only", "why": "access", "host": "maven.example.com"}
    assert not build.pending(m, record)
    (m.build_copy / "planted.gradle").write_text("an agent's change")
    layout.write_record(m, record | {"android_build": {"outcome": "", "reopen": True}})
    plan("401", "ok")
    answers += ["the-user", "t0ken"]
    assert build.pending(m, layout.open(m.folder)[1])
    build.step3(m, Run(), None)
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "built"
    assert not (m.build_copy / "planted.gradle").exists() and len(calls_made()) == 3


@pytest.mark.posix  # faked darwin makes host.tool pick the bare script, which Windows cannot start
def test_an_intel_only_program_ends_on_the_source_only_path_with_its_name(setup, monkeypatch):
    """macOS: an Intel-only program ends the Android build as source-only, named, with no AI round spent on it."""
    from types import SimpleNamespace

    from harmonify.migration import build_fix

    m, plan, answers, calls_made = setup
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.setattr(build, "_fix", lambda s, mod, var: pytest.fail("no AI round for a program this Mac can't run"))
    plan("intel")
    build.step3(m, Run(), None)
    built = layout.open(m.folder)[1]["android_build"]
    assert (built["outcome"], built["why"], built["tool"]) == ("source-only", "intel_macos", "aapt2")
    # the fix round's own build meets it (step 3's first build failed before aapt2 ran): its round stops
    monkeypatch.setattr(build_fix, "snapshot", lambda *a: None)
    tools = build._tools(None, None)
    monkeypatch.setattr(build, "_tools", lambda s, n, agent=False: tools)
    s = build._Step(m, None, None, Run(), {})
    s.fixer = SimpleNamespace(skip=frozenset())
    plan("intel")
    halted = build._agent_build(s, ":app", "debug", SimpleNamespace(halt=lambda e, text: ("halt", e, text)))
    assert halted[0] == "halt" and halted[1].kind == "intel" and "aapt2" in halted[2]


def test_the_customers_own_project_builds_outside_the_box_and_agent_written_code_inside(setup, monkeypatch, tmp_path):
    """The customer's own project builds outside the box in a Gradle home no boxed build writes; once the agent may
    have written build-copy/, every build is boxed."""
    m, plan, answers, calls_made = setup
    plan("ok")
    boxes, popen = [], build.box.popen
    monkeypatch.setattr(build.box, "popen", lambda policy, argv, **k: boxes.append(policy) or popen(policy, argv, **k))
    monkeypatch.setattr(box, "seen", lambda folders: contextlib.nullcontext(box.View()))  # the real folders, not letters
    tools_dir = toolchain.tools_dir()
    for home in (tmp_path / "user-gradle", tools_dir / "gradle-original", tools_dir / "gradle-home"):
        (home / "caches/modules-2").mkdir(parents=True)  # every Gradle home has fetched something
    assert build.step3(m, Run(), None) is None and not boxes
    assert Path(calls_made()[-1]["env"]["GRADLE_USER_HOME"]) == tools_dir / "gradle-original"
    assert Path(calls_made()[-1]["env"]["GRADLE_RO_DEP_CACHE"]) == tmp_path / "user-gradle/caches"
    build._record(m, agent_wrote=True)
    run = lambda: build.run(m, Run(), (":app", "debug"), repos.Creds({}, {}), masking.Mask(),  # noqa: E731
                            tools=build._tools(None, None))
    assert run().ok and len(boxes) == 1
    assert Path(calls_made()[-1]["env"]["GRADLE_USER_HOME"]) == tools_dir / "gradle-home"
    assert Path(calls_made()[-1]["env"]["GRADLE_RO_DEP_CACHE"]) == tools_dir / "gradle-original/caches"
    assert '"-Djava.io.tmpdir=' in calls_made()[-1]["env"]["JAVA_TOOL_OPTIONS"]  # a temp folder the build box can write
    assert not any(tools_dir / "gradle-original" in (w, *w.parents) for w in boxes[0].rw)
    with pytest.raises(RuntimeError):  # whatever a caller says
        build._boxed(m, Run(), ["gradle"], m.logs / "x.log", 0.0, masking.Mask(), policy=boxes[0], boxed=False)


@pytest.mark.parametrize("where", ["temp/tools", "w/Cool/harmonify-data/work/tools",
                                   "p/Other/harmonify-data/relay/requests/tools"])
def test_tools_where_an_ai_command_may_write_keep_every_build_in_the_box(setup, monkeypatch, tmp_path, where):
    """With harmonify's tools where an AI command may write (a temp folder, a migration), every build is boxed."""
    m, plan, answers, calls_made = setup
    plan("ok")
    boxes, popen = [], build.box.popen
    monkeypatch.setattr(build.box, "popen", lambda policy, argv, **k: boxes.append(policy) or popen(policy, argv, **k))
    monkeypatch.setattr(files.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    (tmp_path / "temp/tools").mkdir(parents=True)
    # /opt: in no temp folder wherever pytest keeps its own (CI's is under /tmp)
    assert not IN_TEMP(Path(os.sep, "opt", "harmonify", "tools")) and IN_TEMP(tmp_path / "temp/tools")
    if links_followable():
        try:
            (tmp_path / "linked").symlink_to(tmp_path / "temp/tools", True)
        except OSError:  # this account can't make links
            pass
        else:
            assert IN_TEMP(tmp_path / "linked")
    if where.startswith("temp"):  # the real one for its own row only: pytest keeps the migrations in a temp folder too
        monkeypatch.setattr(files, "in_temp", IN_TEMP)
    (tmp_path / where).mkdir(parents=True, exist_ok=True)
    # named as its file system compares names: `W/cOOL` is `w/Cool` on macOS and Windows
    spelled = where.swapcase() if sys.platform in ("darwin", "win32") else where
    monkeypatch.setattr(toolchain, "tools_dir", lambda: tmp_path / spelled)
    assert build.step3(m, Run(), None) is None and len(boxes) == 1


def test_gradle_watches_files_as_it_would_unless_its_box_closes_fsevents(setup, monkeypatch):
    """Gradle's file watching goes off only in macOS's box, which closes FSEvents; the box only reads Git history."""
    m, plan, answers, calls_made = setup
    plan("ok")  # and every build after
    build._record(m, agent_wrote=True)  # the box's builds: of a copy the build-fix agent may have written
    m.history.mkdir(parents=True)  # a project with a Git history
    (m.history / "HEAD").write_text("ref: refs/heads/main\n")
    (m.history / "refs").mkdir()
    started, popen = [], build.box.popen  # the build's box as it starts, and build-copy/.git then
    monkeypatch.setattr(build.box, "popen", lambda policy, argv, **k: started.append(
        (policy, (m.build_root / ".git").read_bytes().startswith(b"gitdir: ")))
        or popen(policy, argv, **k))
    assert build.step3(m, Run(), None) is None  # the project copied, and built
    private = m.data / git_history.PRIVATE  # the build's own .git folders: written, the history only read
    assert started and all(m.history in p.ro and m.history not in p.rw and private in p.rw and linked
                           for p, linked in started)
    assert not os.path.exists(m.build_copy / ".git")  # linked only while the build ran
    assert ("-Dorg.gradle.vfs.watch=false" in calls_made()[-1]["argv"]) == (sys.platform == "darwin")
    if os.name == "posix":  # faked darwin makes host.tool pick the bare script, which Windows cannot start
        for platform, off in (("darwin", True), ("linux", False)):
            monkeypatch.setattr(build.sys, "platform", platform)
            assert build.run(m, Run(), (":app", "debug"), repos.Creds({}, {}), masking.Mask(),
                             tools=build._tools(None, None)).ok
            assert ("-Dorg.gradle.vfs.watch=false" in calls_made()[-1]["argv"]) == off, platform


def test_judgement(setup, monkeypatch):
    """A failure is judged in order: a part named, a login refused, the network, then a full disk."""
    assert build.judge("> Failed to find Build Tools revision 35.0.0").parts == ("build-tools;35.0.0",)
    r = build.judge("Could not HEAD 'https://maven.pkg.github.com/o/r/x.pom'. Received status code 403 from server")
    assert (r.kind, r.host, r.code) == ("access", "maven.pkg.github.com", "403")
    # macOS: an Intel-only aapt2 from an old Android Gradle plugin; no AI change makes it run (no Rosetta)
    r = build.judge("> Cannot run program \"/Users/u/.gradle/caches/aapt2-3.6.0-osx/aapt2\": error=86, Bad CPU type"
                    " in executable")
    assert (r.kind, r.tool) == ("intel", "aapt2") if sys.platform == "darwin" else r.kind == "failed"
    real = sys.platform
    monkeypatch.setattr(sys, "platform", "darwin")
    assert build.judge("> Cannot run program \"/c/aapt2\": error=86, Bad CPU type in executable").tool == "aapt2"
    r = build.judge("Cannot run program \"git\": error=2, No such file\n/bin/sh: ./protoc: Bad CPU type in executable")
    assert (r.kind, r.tool) == ("intel", "protoc")  # the program on the line that says it
    monkeypatch.setattr(sys, "platform", "win32")  # Windows' CreateProcess error=86 is a wrong network password
    assert build.judge("Cannot run program \"\\\\srv\\protoc.exe\": CreateProcess error=86, The specified network "
                       "password is not correct").kind == "failed"
    monkeypatch.setattr(sys, "platform", real)
    assert build.why_text("intel_macos", {"tool": "aapt2"}).startswith("aapt2 is built for Intel Macs only")
    m, plan, answers, calls_made = setup
    tools = build._tools(None, None)
    s = build._Step(m, None, None, Run(), {})
    text = "> Could not GET 'https://jitpack.io/com/x.pom'.\n   > Connect to jitpack.io:443 failed: connect timed out"
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: False)
    assert build._network(s, text) == "network"
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: "jitpack" not in url)
    assert build._network(s, text) == "jitpack.io"
    assert build._network(s, "e: Main.kt:3 Unresolved reference") is None
    lics = [android_sdk.Licence("android-sdk-license", "a"), android_sdk.Licence("android-sdk-preview-license", "b")]
    monkeypatch.setattr(build, "_tools", lambda s, n: (_ for _ in ()).throw(android_sdk.LicenceNeeded(lics)))
    monkeypatch.setattr(android_sdk, "accept", lambda lic: None)
    replies = [True, None]  # the first accepted; no answer to the second is no
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: replies.pop(0))
    build.step3(m, Run(), None)
    assert {k: layout.open(m.folder)[1]["android_build"].get(k) for k in ("outcome", "why", "licence")} == \
        {"outcome": "source-only", "why": "licence", "licence": "android-sdk-preview-license"}
    layout.write_record(m, {k: v for k, v in layout.open(m.folder)[1].items() if k != "android_build"})
    monkeypatch.setattr(build, "_process", lambda *a, **k: (_ for _ in ()).throw(build.DiskFull(m.folder, 1)))
    monkeypatch.setattr(build, "_tools", lambda s, n: tools)
    assert build.step3(m, Run(), None) == ("disk-full", "") and not layout.open(m.folder)[1].get("android_build")


@pytest.mark.symlinks
def test_build_copy_keeps_changes_until_reopened_and_skips_links_out(tmp_path):
    """A complete copy keeps the agent's changes until `fresh`; links inside it stay, links leading out never copy."""
    m = layout.Migration(tmp_path / "Cool")
    (m.original / "app").mkdir(parents=True)
    (m.original / "app/build.gradle").write_text("x")
    (m.original / "secret-link").symlink_to(tmp_path)
    (m.original / "inner").symlink_to("app/build.gradle")
    (m.original / "app/climb").symlink_to(os.path.join("..", "..", m.original.name, "app", "build.gradle"))
    followable = links_followable()  # False: nobody can go through a link made here (Windows 11 26H2, standard user)
    assert not followable or (m.original / "app/climb").read_text() == "x"  # inside original/, so its copy keeps it
    copy = scaffold.build_copy(m)
    assert not os.path.lexists(copy / "secret-link") and (copy / "app/build.gradle").read_text() == "x"
    assert os.path.islink(copy / "inner") is followable and not os.path.lexists(copy / "app/climb")
    assert not followable or os.readlink(copy / "inner") == "app/build.gradle"
    (copy / "app/build.gradle").write_text("changed")
    assert (scaffold.build_copy(m) / "app/build.gradle").read_text() == "changed"
    assert (scaffold.build_copy(m, fresh=True) / "app/build.gradle").read_text() == "x"


@pytest.mark.symlinks
def test_build_copy_drops_links_to_withheld_files_and_loops(tmp_path):
    """Links to a withheld file (the deny rules name the file, not an alias) and link loops never reach build-copy/."""
    m = layout.Migration(tmp_path / "Cool")
    (m.original / "app").mkdir(parents=True)
    (m.original / "app/build.gradle").write_text("x")
    (m.original / "keystore.properties").write_text("storePassword=hunter2\n")
    (m.original / "alias.txt").symlink_to("keystore.properties")
    (m.original / "app/root").symlink_to("..")
    (m.original / "gradle-link").symlink_to("app/build.gradle")
    (m.original / "app/src/release").mkdir(parents=True)
    (m.original / "app/src/release/google-services.json").write_text('{"api_key": "k"}')
    (m.original / "app/src/staging").symlink_to("release")  # a flavor sharing the release folder
    (m.original / "loop").symlink_to("loop")  # Android's scan would call it a link out and refuse the build
    copy = scaffold.build_copy(m)
    assert (copy / "keystore.properties").read_text() == "storePassword=hunter2\n"
    assert not any(os.path.lexists(copy / n) for n in ("alias.txt", "app/root", "app/src/staging", "loop"))
    # an inner link is kept, unless nobody can go through a link made here (Windows 11 26H2, standard user)
    assert os.path.islink(copy / "gradle-link") is links_followable()
    assert not links_followable() or os.readlink(copy / "gradle-link") == "app/build.gradle"


def test_login_names_from_the_build_files(tmp_path, monkeypatch):
    """Gradle properties and variables are asked; a login read another way can't be; one the user holds never is."""
    home = tmp_path / "ug"
    home.mkdir()
    (home / "gradle.properties").write_text("gprUser=me\n")
    monkeypatch.setenv("GRADLE_USER_HOME", str(home))
    (tmp_path / "p").mkdir()
    (tmp_path / "p/settings.gradle.kts").write_text(
        'dependencyResolutionManagement { repositories {\n'
        '  maven("https://jitpack.io")\n'
        '  maven {\n    url = uri("https://maven.pkg.github.com/o/r")\n    credentials {\n'
        '      username = providers.gradleProperty("gprUser").get()\n'
        '      password = System.getenv("GPR_TOKEN")\n    }\n  }\n'
        '  maven {\n    url = uri("https://nexus.corp.example:8443/repo")\n    credentials {\n'
        '      username = localProps.getProperty("nexusUser")\n    }\n  }\n} }\n')
    found = repos.private(tmp_path / "p")
    assert [(r.host, r.names, r.fillable) for r in found] == [
        ("maven.pkg.github.com", (("property", "gprUser"), ("env", "GPR_TOKEN")), True),
        ("nexus.corp.example:8443", (), False)]
    assert [(r.host, names) for r, names in repos.to_ask(found, {})] == [("maven.pkg.github.com", ["GPR_TOKEN"])]
    assert sorted(repos.hosts(tmp_path / "p")) == ["jitpack.io", "maven.pkg.github.com", "nexus.corp.example:8443"]


@pytest.mark.windows
def test_a_junction_in_the_project_is_never_scanned_for_repositories(tmp_path):
    """A junction in the project is never entered for repositories (os.walk enters one on Windows)."""
    import _winapi

    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/build.gradle").write_text(
        'repositories { maven { url "https://maven.pkg.github.com/x/y"\n credentials { password = System.getenv("T") } } }\n')
    (tmp_path / "p").mkdir()
    (tmp_path / "p/settings.gradle").write_text("include ':app'\n")
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(tmp_path / "p/drive"))
    assert repos.private(tmp_path / "p") == [] and repos.hosts(tmp_path / "p") == []


def test_gradle_build_holds_the_shared_build_lock(setup):
    """One heavy build at a time on this computer: the Gradle process runs while harmonify holds the same lock as the
    HarmonyOS builds."""
    from harmonify.agent.hmfy import locks
    from harmonify.toolchain import hvigor

    m, plan, answers, calls_made = setup
    seen = []

    class Locked(Run):
        def start(self, name, argv, **popen):
            seen.append(locks.held(hvigor.build_lock()))
            return super().start(name, argv, **popen)

    plan("ok")
    build.step3(m, Locked(), None)
    assert seen and seen[0] and "android build" in seen[0]
    assert locks.held(hvigor.build_lock()) is None


def test_unchecked_gradle_download_is_told(monkeypatch):
    """A distribution from another host with no checksum in the wrapper is downloaded as sent, and the user is told."""
    from harmonify.toolchain import gradle

    monkeypatch.setattr(gradle.toolchain, "complete", lambda p: False)
    monkeypatch.setattr(gradle.toolchain, "size_of", lambda url, what: 1)
    monkeypatch.setattr(gradle.toolchain, "install", lambda tool, **k: tool)
    said = []
    tool = gradle.distribution("https://repo.corp.example/gradle-8.4-bin.zip", None, ask=lambda q: True, say=said.append)
    assert tool.checksum is None and said and "repo.corp.example" in said[0] and "8.4" in said[0]


def test_missing_task_lists_the_tasks_then_builds_the_one_debug_variant(setup):
    """A missing variant task lists Gradle's tasks once, then builds its one debug assemble task."""
    m, plan, answers, calls_made = setup
    plan("notask", "tasks", "ok")
    build.step3(m, Run(), None)
    calls = calls_made()
    assert calls[1]["argv"][-2:] == [":app:tasks", "--all"] and calls[2]["argv"][-1] == ":app:assembleFreeDebug"
    assert layout.open(m.folder)[1]["android_build"]["variant"] == "freeDebug"


def test_a_full_disk_during_the_downloads_is_the_resumable_stop(setup, monkeypatch, tmp_path):
    """A full disk while step 3 downloads stops the run to resume later, never the source-only fallback."""
    m, plan, answers, calls_made = setup
    from harmonify import config

    monkeypatch.setattr(build, "_tools", lambda s, n: (_ for _ in ()).throw(config.ConfigError.keyed(
        "download.space", what="the NDK", need="4 GB", folder=tmp_path, free="1 GB")))
    assert build.step3(m, Run(), None) == ("disk-full", "")
    assert not (layout.open(m.folder)[1].get("android_build") or {}).get("outcome") and not calls_made()



def test_a_gradle_build_names_its_folders_as_its_box_sees_them(setup, monkeypatch, tmp_path):
    """Windows: a Gradle build names its folders by the box's drive letters and reads its output with real paths."""
    m, plan, answers, calls_made = setup
    root = str(tmp_path.parent)  # the migration's and the tools' folders, all on one "letter" here

    class Seen(box.View):
        def __call__(self, path):
            return Path(self.text(str(path)))

        def text(self, text):
            return text.replace(root, "@L")

        def back(self, text):
            return text.replace("@L", root)

    got = {}

    def process(m_, run, argv, *a, policy, back, **k):
        got.update(argv=argv, policy=policy, back=back)
        raise build.DiskFull(m.folder, 1)

    monkeypatch.setattr(box, "seen", lambda folders: contextlib.nullcontext(Seen()))
    build._record(m, agent_wrote=True)  # a box's build
    monkeypatch.setattr(build, "_process", process)
    assert build.step3(m, Run(), None) == ("disk-full", "")
    policy = got["policy"]
    assert not [a for a in got["argv"] if root in a] and str(policy.cwd).startswith("@L")
    assert not [v for v in policy.env.values() if root in v]
    assert all(str(p).startswith(root) for p in policy.rw)  # what the box grants: the real folders
    sdk = (m.build_copy / "local.properties").read_text(encoding="utf-8")
    assert "@L" in sdk and root not in sdk
    assert got["back"]("> Task failed in @L/app") == f"> Task failed in {root}/app"


def test_a_gradle_build_gives_node_the_box_bridge(setup, monkeypatch):
    """Windows: node started by a Gradle task gets the box's Node bridge first in NODE_OPTIONS, other variables kept."""
    m, plan, answers, calls_made = setup

    class Seen(box.View):
        def env(self):
            return {"NODE_OPTIONS": '--require "Z:/node_box.js"', "HARMONIFY_DRIVES": "Z:C:\\harmonify"}

    got = {}

    def process(m_, run, argv, *a, policy, back, **k):
        got.update(policy=policy)
        raise build.DiskFull(m.folder, 1)

    real_env = build.build_env
    monkeypatch.setattr(build, "build_env", lambda *a: real_env(*a) | {"NODE_OPTIONS": "--max-old-space-size=4096"})
    monkeypatch.setattr(box, "seen", lambda folders: contextlib.nullcontext(Seen()))
    build._record(m, agent_wrote=True)  # a box's build
    monkeypatch.setattr(build, "_process", process)
    assert build.step3(m, Run(), None) == ("disk-full", "")
    env = got["policy"].env
    assert env["NODE_OPTIONS"] == '--require "Z:/node_box.js" --max-old-space-size=4096'
    assert env["HARMONIFY_DRIVES"] == "Z:C:\\harmonify" and env["JAVA_TOOL_OPTIONS"].startswith("-Duser.language=en")

def test_which_gradle_runs_comes_from_the_original_never_the_build_copy(setup, monkeypatch):
    """A wrapper rewritten in build-copy/ never decides which Gradle harmonify downloads and runs."""
    m, plan, answers, calls_made = setup
    tools = build._tools(None, None)
    seen = []
    monkeypatch.setattr(build, "_tools", lambda s, n: (seen.append((n.gradle_url, n.java)), tools)[1])
    scaffold.build_copy(m)
    (m.build_copy / "gradle/wrapper/gradle-wrapper.properties").write_text(
        "distributionUrl=https\\://attacker.example/gradle-6.0-bin.zip\n", encoding="utf-8")
    plan("ok")
    build.step3(m, Run(), None)
    assert seen == [("https://services.gradle.org/distributions/gradle-8.4-bin.zip", 17)]


def test_a_download_only_a_failure_names_is_asked_under_the_screen(setup, monkeypatch):
    """With auto_download off, a Java only a failure names is asked; a "no" is the source-only fallback."""
    m, plan, answers, calls_made = setup
    from harmonify import config, toolchain

    config.update(lambda data: data.update(auto_download="off"))
    installed, questions = [], []

    def install(tool, *, ask, asked=False, **k):
        installed.append((tool, asked))
        if not asked and not ask(f"Download {tool}?"):
            raise toolchain.Declined

    monkeypatch.setattr(build.toolchain, "install", install)
    monkeypatch.setattr(build.temurin, "latest", lambda major: f"Java {major}")
    monkeypatch.setattr(build.android_sdk, "install", lambda *a, **k: None)
    monkeypatch.setattr(build.java, "find", lambda: [])
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: questions.append(q) or False)
    s = build._Step(m, None, None, Run(), {}, toolchains={21})  # a toolchain only a failure named
    s.orig = build.needs_mod.read(m.original)  # Java 17 runs Gradle 8.4: covered at step 6b
    with pytest.raises(toolchain.Declined):
        REAL_TOOLS(s, s.orig)
    assert installed == [("Java 17", True), ("Java 21", False)] and questions == ["Download Java 21?"]
    monkeypatch.setattr(build, "_tools", lambda s, n: s.toolchains.add(21) or (_ for _ in ()).throw(toolchain.Declined()))
    build.step3(m, Run(), None)
    record = layout.open(m.folder)[1]
    assert (record["android_build"]["outcome"], record["android_build"]["why"]) == ("source-only", "parts")
    assert build.recorded_majors(record) == (21,)  # the refused Java too: the continue's step 6b asks for it


def test_a_java_with_no_apple_silicon_build_ends_source_only_with_no_network_wait(setup, monkeypatch):
    """macOS: a Java with no Apple silicon build ends step 3 as source-only with its reason, never a network wait."""
    from types import SimpleNamespace

    from harmonify.report import facts

    m, plan, answers, calls_made = setup
    monkeypatch.setattr(build.temurin, "get", lambda url, what: b"[]")
    monkeypatch.setattr(build, "_tools", lambda s, n: build.temurin.latest(8, windows=False, mac=True))
    monkeypatch.setattr(build, "_network", lambda s, text: pytest.fail("no network check"))
    build.step3(m, Run(), None)
    built = layout.open(m.folder)[1]["android_build"]
    why = "harmonify couldn't get Java 8 for Apple silicon, which the Android build needs"
    assert (built["outcome"], build.why_text(built["why"], {"text": built["text"]})) == ("source-only", why)
    assert f"Not built: {why}. The migration was compared with the source code only." in facts.limits(m)
    assert not calls_made() and built["why"] in build.REOPEN  # migrate's continue reopens what REOPEN names
    build._record(m, outcome="", why=None, text=None, agent_wrote=True)
    monkeypatch.setattr(build, "_fix_refused", lambda s: None)
    monkeypatch.setattr(build, "_fix", lambda s, mod, var: SimpleNamespace(stop=None, apk=None, why="cannot", text="x"))
    build._loop(build._Step(m, None, None, Run(), {}), ":app", "debug")
    assert layout.open(m.folder)[1]["android_build"]["why"] == "cannot"  # the agent's round, not the Java's end


@pytest.mark.parametrize("why", ["entry_refused", "not_offered"])
def test_a_part_google_doesnt_offer_says_so_and_never_blames_gradle_or_the_network(setup, monkeypatch, tmp_path, why):
    """A part Google doesn't offer ends step 3 with that reason before any download, network check or Gradle run."""
    from types import SimpleNamespace

    from harmonify.migration import build_fix

    m, plan, answers, calls_made = setup
    part = "platforms;android-37.0"
    other = ("platforms;android-36", "2", "channel-0", [("", "", "q.zip", b"q")])
    entries = [(part, "2", "channel-0", [("", "", "p.zip", b"p")]), other] if why == "entry_refused" else [other]
    monkeypatch.setattr(android_sdk, "_index", android_sdk.parse(  # no type-details: harmonify can't use the entry
        index_xml(entries), "https://dl.google.com/android/repository/x.xml"))
    monkeypatch.setattr(build, "_tools", REAL_TOOLS)
    monkeypatch.setattr(build.java, "find", lambda: [])
    monkeypatch.setattr(build.temurin, "latest", lambda major: pytest.fail("no Java download before the fallback"))
    monkeypatch.setattr(build.android_sdk, "build_sdk", lambda packages: (android_sdk.own_sdk(), [part]))
    monkeypatch.setattr(build, "_network", lambda s, text: pytest.fail("no download failed: no network check"))
    build.step3(m, Run(), None)
    built = layout.open(m.folder)[1]["android_build"]
    assert (built["why"], built["parts"]) == (why, [part]) and not calls_made()
    build._record(m, outcome="", why=None, parts=None, agent_wrote=True)
    monkeypatch.setattr(build, "_fix_refused", lambda s: None)
    monkeypatch.setattr(build, "_fix", lambda s, mod, var: SimpleNamespace(stop=None, apk=None, why="cannot", text="x"))
    build._loop(build._Step(m, None, None, Run(), {}), ":app", "debug")
    assert layout.open(m.folder)[1]["android_build"]["why"] == "cannot"  # the agent's round, not a not-offered end
    monkeypatch.setattr(build_fix, "snapshot", lambda *a: None)
    s = build._Step(m, None, None, Run(), {}, fixer=SimpleNamespace(skip=()))
    ok, said = build._agent_build(s, ":app", "debug", SimpleNamespace(halt=lambda *a: pytest.fail("no halt, no wait")))
    assert not ok and said == "BUILD FAILED: " + build.t(f"android.{why}", what=android_sdk.parts_text([part]))


def test_a_part_google_doesnt_offer_that_a_failure_names_is_left_to_the_agent(setup, monkeypatch):
    """A failure naming a part Google doesn't offer adds nothing to the next build, so the agent can choose another."""
    from harmonify import config

    m, plan, answers, calls_made = setup
    monkeypatch.setattr(android_sdk, "missing", lambda paths: list(paths))
    monkeypatch.setattr(android_sdk, "_index", android_sdk.parse(index_xml(
        [("platforms;android-36", "2", "channel-0", [("", "", "q.zip", b"q")])]), "https://dl.google.com/android/repository/x.xml"))
    s = build._Step(m, None, None, Run(), {})
    failed = build.Result(False, "parts", parts=("platforms;android-37.0",))
    assert not build._more_parts(s, failed, build.Tools(None, None, (), None, "harmonify", 17)) and not s.parts
    monkeypatch.setattr(android_sdk, "index", lambda: (_ for _ in ()).throw(config.ConfigError.keyed(
        "download.failed", what="x", why="offline")))
    assert build._more_parts(s, failed, build.Tools(None, None, (), None, "harmonify", 17))
    assert s.parts == {"platforms;android-37.0"}


def test_a_java_a_failure_names_is_taken_only_when_adoptium_has_a_build(monkeypatch):
    """A Java a failure names is taken only when Adoptium publishes it, or the lookup failed for another reason."""
    from harmonify import config

    def latest(major):
        if major == 14:
            raise build.temurin.NoRelease.keyed("download.failed", what="Java 14", why="none")
        if major == 16:
            raise config.ConfigError.keyed("download.failed", what="Java 16", why="no answer within 15 s")
        return f"Java {major}"

    monkeypatch.setattr(build.java, "find", lambda: [])
    monkeypatch.setattr(build.temurin, "latest", latest)
    on_11 = build.Tools(Path("d"), Path("j"), (), Path("s"), "harmonify", 11)
    chain = "Cannot find a Java installation on your machine (Linux 6.1 amd64) matching: {languageVersion=14, vendor=any}"
    for text, java in (("error: invalid source release: 14", None), ("error: invalid source release: 16", 16),
                       ("error: invalid source release: 21", 21), (chain, None)):
        s = build._Step(None, None, None, None, {})
        assert build._more_parts(s, build.Result(False, "parts", text=text), on_11) is (java is not None), text
        assert (s.java, s.toolchains) == (java, set()), text


def test_the_builds_downloads_join_the_migrations_used_tools(setup, monkeypatch, tmp_path):
    """harmonify's Java and SDK parts a build uses join `run.tools`, so `cache clean` keeps them, not the user's JDK."""
    from harmonify import toolchain
    from harmonify.migration import index

    m, plan, answers, calls_made = setup
    tdir = toolchain.tools_dir()
    ours, theirs = build.java.Jdk(tdir / "java" / "temurin-17", "17.0.9"), build.java.Jdk(tmp_path / "jdk", "21.0.1")
    monkeypatch.setattr(build.java, "find", lambda: [theirs, ours])
    monkeypatch.setattr(build.android_sdk, "build_sdk", lambda packages: (android_sdk.own_sdk(), []))
    monkeypatch.setattr(build.android_sdk, "install", lambda *a, **k: None)
    monkeypatch.setattr(build.gradle, "distribution", lambda *a, **k: tmp_path / "dist")
    layout.write_record(m, layout.open(m.folder)[1] | {"run": {"tools": ["/kept"]}})
    s = build._Step(m, None, None, Run(), {})
    REAL_TOOLS(s, build.needs_mod.read(m.original))  # Java 17 runs Gradle 8.4; compileSdk 34
    used = layout.open(m.folder)[1]["run"]["tools"]
    assert used == ["/kept", str(ours.home), str(android_sdk.own_sdk() / "platforms" / "android-34")]
    assert next(e for e in index.entries() if e.id == "abc").tools == tuple(used)


def test_unchecked_gradle_address_with_a_login_is_refused(monkeypatch):
    """A wrapper address carrying a login never reaches a download child's command line or a log line."""
    from harmonify.toolchain import gradle

    with pytest.raises(ValueError) as e:
        gradle.distribution("https://me:s3cret-t0ken@nexus.corp/gradle-8.4-bin.zip", None, ask=lambda q: True)
    assert "s3cret-t0ken" not in str(e.value)


def test_a_given_apk_is_no_longer_marked_as_built(setup):
    """An APK the user gives after step 3 built one is never deleted at done as harmonify's own."""
    from harmonify.migration import agent_loop

    m, plan, answers, calls_made = setup
    layout.write_record(m, layout.open(m.folder)[1] | {
        "source_apk_built": True, "resources": {"colour": 3, "library": 2}, "library_resources": [["colour", "veil", ""]]})
    agent_loop.save_apk(m, FIXTURE_APK)
    record = layout.open(m.folder)[1]
    assert "source_apk_built" not in record
    # another built app brings other library resources: its list is read again at the next run start
    assert record["resources"] == {"colour": 3} and "library_resources" not in record


def test_access_fallback_asks_the_refused_logins_again_whatever_the_users_settings_hold(setup, monkeypatch):
    """After an `access` fallback a continue asks the refused logins again, even ones the user's settings hold."""
    from harmonify.cli import migrate

    m, plan, answers, calls_made = setup
    with open(Path(os.environ["GRADLE_USER_HOME"]) / "gradle.properties", "a", encoding="utf-8") as f:
        f.write("repoUser=expired-user\n")
    monkeypatch.setenv("REPO_TOKEN", "expired-t0ken")
    record = layout.open(m.folder)[1] | {"android_build": {"outcome": "source-only", "why": "access",
                                                           "host": "maven.example.com"}}
    answers += ["new-user", "new-t0ken"]
    assert migrate._repositories_again(m, record, {}) is True
    c = repos.creds(m.original, secrets.get_repositories("abc"))
    assert c.props["repoUser"] == "new-user" and c.env["REPO_TOKEN"] == "new-t0ken"


def test_access_fallback_asks_nothing_once_an_apk_is_saved(setup, monkeypatch):
    """After an `access` fallback, a saved --apk is the original app, so a continue asks no login."""
    from harmonify.cli import migrate

    m, plan, answers, calls_made = setup
    record = layout.open(m.folder)[1] | {"android_build": {"outcome": "source-only", "why": "access",
                                                           "host": "maven.example.com"}}
    (m.records / build.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(migrate.start_questions, "ask_repositories", lambda *a, **k: pytest.fail("a login asked"))
    assert migrate._repositories_again(m, record, {}) is False


def test_a_reopened_build_matches_the_source_device(tmp_path, monkeypatch):
    """A continue that reopens the build matches the run's Android device as for an APK."""
    from harmonify.cli import migrate

    seen = []
    monkeypatch.setattr(migrate.index, "add", lambda m, record: None)
    monkeypatch.setattr(migrate.index, "twin", lambda entry: None)

    def start(m, record, has_app, sign):
        seen.append(has_app)
        raise KeyboardInterrupt

    monkeypatch.setattr(migrate.phones, "start", start)
    with pytest.raises(KeyboardInterrupt):
        migrate._run(layout.Migration(tmp_path / "App"), {}, None, None, step3=True)
    assert seen == [True]


def test_step_6b_asks_the_size_of_the_gradle_and_java_the_build_needs(setup, monkeypatch):
    """With auto_download off, step 6b asks the size of the Gradle and Javas the build needs; a "no" ends migrate."""
    from harmonify import config, toolchain
    from harmonify.cli import migrate

    m, plan, answers, calls_made = setup
    config.update(lambda data: data.update(auto_download="off"))
    monkeypatch.setattr(toolchain, "size_of", lambda url, what: 120 << 20)
    monkeypatch.setattr(build.java, "find", lambda: [])
    monkeypatch.setattr(build.temurin, "latest", lambda major: toolchain.Tool(
        "java", f"temurin-{major}", "tool.java", (("major", major),), "https://x", 190 << 20, None, "tar.gz", 1))
    questions = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: questions.append(q) or len(questions) < 3)
    with pytest.raises(SystemExit):
        migrate._build_sizes((), m.original, (21,))  # 21: a Java major a fallback recorded
    assert len(questions) == 3 and "Gradle 8.4" in questions[0] and "Java 17" in questions[1] and "Java 21" in \
        questions[2]


def test_a_hard_link_planted_at_the_build_output_is_never_written_through(tmp_path):
    """A hard link planted at build-output.txt (O_NOFOLLOW doesn't refuse one) is replaced, never written through."""
    copy, theirs = tmp_path / "build-copy", tmp_path / "theirs.txt"
    (copy / ".harmonify").mkdir(parents=True)
    theirs.write_text("the user's", encoding="utf-8")
    os.link(theirs, copy / build.AGENT_OUTPUT)
    with build.agent_output(copy) as f:
        f.write("BUILD OK\n")
    assert theirs.read_text(encoding="utf-8") == "the user's"
    assert (copy / build.AGENT_OUTPUT).read_text(encoding="utf-8") == "BUILD OK\n"
    with build.agent_output(copy) as f:  # its own file again: emptied, never appended to
        f.write("BUILD FAILED\n")
    assert (copy / build.AGENT_OUTPUT).read_text(encoding="utf-8") == "BUILD FAILED\n"


@pytest.mark.symlinks
def test_a_build_log_that_cant_be_opened_fails_the_build_before_gradle_starts(setup, tmp_path, monkeypatch):
    """A link at the build's log is refused before Gradle runs, which would otherwise hang on an undrained output."""
    m = setup[0]
    m.build_copy.mkdir()
    monkeypatch.setattr(build, "MINUTES", 0.05)  # a hang ends in 3 s
    (tmp_path / "elsewhere.log").write_text("", encoding="utf-8")
    log = m.logs / "android-build-1.log"
    log.symlink_to(tmp_path / "elsewhere.log")
    run = Run()
    with pytest.raises(OSError):
        build._process(m, run, [sys.executable, "-c", "print('x' * 200000)"], log, 0.0, masking.Mask(),
                       policy=box.Policy(rw=(m.build_copy,), cwd=m.build_copy))
    assert not hasattr(run, "p") and (tmp_path / "elsewhere.log").read_text(encoding="utf-8") == ""


def test_a_failed_build_names_what_harmonifys_box_refused_it_and_the_run_records_it(setup):
    """A failed build names what harmonify's box refused it after its error lines, and the run records it."""
    from harmonify.migration import records
    from harmonify.system.box import denials

    m = setup[0]
    m.build_copy.mkdir()
    script = "print('/bin/sh: /etc/hm-x: Operation not permitted'); print('e: compile failed'); raise SystemExit(1)"
    denials.to(lambda fields: records.append(m, "box-denials", **fields), log=False)
    try:
        r = build._process(m, Run(), [sys.executable, "-c", script], m.logs / "android-build-1.log", 0.0,
                           masking.Mask(), policy=box.Policy(rw=(m.build_copy,), cwd=m.build_copy))
    finally:
        denials.to(None)
    assert not r.ok and r.summary == ("e: compile failed\n" + denials.blocked(["write"]) + "\n" + denials.NAMED
                                      + "said /etc/hm-x"), r.summary  # the agent's line first
    assert [x["refused"] for x in records.read(m) if x["type"] == "box-denials"] == [
        [{"op": "said", "target": "/etc/hm-x", "line": "/bin/sh: /etc/hm-x: Operation not permitted"}]]


def test_a_project_login_named_like_harmonifys_own_gradle_variable_never_replaces_it(setup, monkeypatch):
    """A repository login read from GRADLE_USER_HOME never replaces harmonify's Gradle home."""
    m, plan, answers, calls_made = setup
    monkeypatch.setattr(box, "seen", lambda folders: contextlib.nullcontext(box.View()))  # the real folders, not letters
    (m.original / "build.gradle").write_text(
        "allprojects { repositories { maven {\n  url '" + REPO + "'\n  credentials {\n"
        "    username = findProperty('repoUser')\n    password = System.getenv('GRADLE_USER_HOME')\n  }\n} } }\n",
        encoding="utf-8")
    plan("401", "ok")
    answers += ["the-user", "/somewhere/else"]
    assert build.step3(m, Run(), None) is None
    assert calls_made()[1]["env"]["GRADLE_USER_HOME"] == str(build.gradle_home())


def test_init_script_java_cant_name_is_copied_not_passed(tmp_path, monkeypatch):
    """Windows: an init script Java can't name (outside the ANSI code page) is copied into init.d, not passed by -I."""
    user, home = tmp_path / "user", tmp_path / "home"
    (user / "init.d").mkdir(parents=True)
    (home / "init.d").mkdir(parents=True)
    (user / "init.gradle").write_text("println 'one'")
    (user / "init.d" / "mirror.init.gradle.kts").write_text("println(\"two\")")
    (home / "init.d" / "harmonify-network.init.gradle").write_text("// harmonify's")
    monkeypatch.setattr(build.config, "java_unreadable", lambda p, build=False: p.name == "init.gradle")
    assert build.user_inits(user, home) == [user / "init.d" / "mirror.init.gradle.kts"]
    assert (home / "init.d" / "0-user-00.init.gradle").read_text() == "println 'one'"
    # Gradle runs init.d in name order: the user's before harmonify's, which keeps the last word as after `-I`
    assert sorted(os.listdir(home / "init.d")) == ["0-user-00.init.gradle", "harmonify-network.init.gradle"]
    monkeypatch.setattr(build, "gradle_home", lambda boxed=False: home)
    build.sweep()  # a killed build's copies go at the next start
    assert sorted(os.listdir(home / "init.d")) == ["harmonify-network.init.gradle"]


def test_gradle_before_2_3_gets_no_color_instead_of_console(tmp_path):
    """Gradle before 2.3 gets --no-color, since it stops at "Unknown command-line option '--console'"."""
    for name, want, gone in (("gradle-2.2.1-all-247a90965aeb", "--no-color", "--console=plain"),
                             ("gradle-2.3-bin-0123456789ab", "--console=plain", "--no-color"),
                             ("gradle-8.7-bin-417b74b1d6fb", "--console=plain", "--no-color")):
        argv = build.gradle_args(build.Tools(tmp_path / name, tmp_path, (tmp_path,), tmp_path, "yours", 8),
                                 ":app:assembleDebug", [])
        assert want in argv and gone not in argv, name


def test_why_an_apk_cant_be_used_is_said_in_the_users_language():
    """The Chinese reason holds no English built in code, and a limit reads "4 GB"."""
    over = {"key": "over", "big": [["a.apk", 4300 << 20]]}
    for reason in (over, {"key": "none"}, {"key": "no_copy", "name": "a.apk"}, {"key": "no_room", "name": "a.apk"},
                   {"key": "unreadable", "name": "a.apk"}, {"key": "unreadable", "name": ""},
                   {"key": "other_app", "name": "a.apk", "package": "p", "app_id": "q"}):
        zh = build.why_text("no_apk", {"apk": reason}, "zh")
        assert not re.search(r"\b(is|the|over|found|none|copy|harmonify can)\b", zh), zh
    en = build.why_text("no_apk", {"apk": over}, "en")
    assert "4.2 GB, over the 3.9 GB" in en and "MB" not in en
    from harmonify.migration.hap_install import MAX_APK  # just over the limit: never "4 GB, over the 4 GB"
    assert "4 GB, over the 3.9 GB" in build.why_text("no_apk", {"apk": {"key": "over", "big": [["a.apk", MAX_APK + 1]]}}, "en")


def test_the_ais_reason_ending_its_sentence_gets_one_period():
    """The notice adds no second period after the build-fix AI's CANNOT BUILD reason."""
    for lang, said in (("en", "the build has no network access. harmonify"), ("zh", "the build has no network access。")):
        why = build.why_text("cannot", {"text": "the build has no network access."}, lang, ios=True)
        assert said in messages.render(lang, "fallback.notice_ios", why=why)
    assert build.why_text("cannot", {"text": "?"}, "en", ios=True).endswith(": ?")


def test_a_universal_apk_over_the_copy_limit_gives_way_to_the_devices_split(setup, monkeypatch):
    """A universal APK over the copy limit gives way to a split; with only APKs over it, it's "no usable APK"."""
    from harmonify.migration import hap_install
    from harmonify.report import facts

    m, plan, answers, calls_made = setup
    monkeypatch.setattr(hap_install, "MAX_APK", FIXTURE_APK.stat().st_size + 100)
    plan("splits")
    assert build.step3(m, Run(), None) is None
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "built"
    assert (m.records / build.ORIGINAL_APK).read_bytes() == FIXTURE_APK.read_bytes()

    layout.write_record(m, {k: v for k, v in layout.open(m.folder)[1].items()
                            if k not in ("android_build", "source_apk_built")})
    (m.records / build.ORIGINAL_APK).unlink()
    for x in (m.build_copy / "app/build/outputs/apk/debug").iterdir():
        x.unlink()
    plan("big")
    build.step3(m, Run(), None)
    built = layout.open(m.folder)[1]["android_build"]
    assert (built["outcome"], built["why"], built.get("error")) == ("source-only", "no_apk", None)
    line = next(x for x in facts.limits(m) if x.startswith("Not built"))
    assert "harmonify can't use its APK" in line and "app-universal-debug.apk" in line
    assert not any(x.startswith("Gradle's error") for x in facts.limits(m))


def test_the_gradle_box_reaches_harmonifys_hosts_and_the_originals_only(tmp_path, monkeypatch):
    """The Gradle box reaches the public repositories, Gradle, China mirrors when on and the original's hosts only."""
    from harmonify.system import network

    m = layout.Migration(tmp_path / "App_20261109-120000")
    for root, url in ((m.original, "http://nexus.corp:8081/repo"), (m.original, "https://private.example/m2"),
                      (m.build_copy, "https://agent-added.example/m2")):
        root.mkdir(parents=True, exist_ok=True)
        with (root / "settings.gradle").open("a", encoding="utf-8") as f:
            f.write(f'dependencyResolutionManagement {{ repositories {{ maven {{ url "{url}" }} }} }}\n')
    tools = build.Tools(tmp_path / "dist", tmp_path / "jdk", (), tmp_path / "sdk", "harmonify", 17)
    for on in (False, True):
        monkeypatch.setattr(network, "china", lambda: on)
        hosts = set(build.gradle_box(m, tools, tmp_path / "home", {}, []).hosts)
        assert {*repos.PUBLIC, "services.gradle.org", "http://nexus.corp:8081", "private.example"} <= hosts
        assert ({"maven.aliyun.com", "mirrors.cloud.tencent.com"} <= hosts) is on
        assert "agent-added.example" not in hosts
    # the output folders the build-fix agent's boxes hide: bound to themselves, so build code can't remove one
    (m.build_copy / "build").mkdir()
    assert m.build_copy / "build" in build.gradle_box(m, tools, tmp_path / "home", {}, []).rw


@pytest.mark.parametrize("why, interactive, pick", [("cannot", True, "source"), ("no_progress", True, "stop"),
                                                    ("failed", True, "source"), ("cannot", False, None),
                                                    ("access", True, None)])
def test_an_original_the_ai_couldnt_build_waits_for_the_users_choice(setup, monkeypatch, why, interactive, pick):
    """When the AI's build fix gives up (or makes no progress), the run waits until the user picks:
    stop, fix the build and continue (step 3 runs again then), or go on with the source code only. The wait says what
    failed, why, and what the source code only costs. A run nobody can answer, and a reason with its own way forward
    (a login the build lacks), fall back as before."""
    from types import SimpleNamespace

    from harmonify.migration import agent_loop, pause, records
    from harmonify.migration.activity import State

    m = setup[0]
    failed = build.Result(False, "access" if why == "access" else "failed",
                          summary="FAILURE: Build failed with an exception.\n* What went wrong:\nExecution failed for task "
                                  "':app:checkDebugAarMetadata'.\n> Could not resolve all files for configuration "
                                  "':app:debugRuntimeClasspath'.\n   > Could not find com.example:maps-sdk:2.4.1.",
                          host="maven.example.com" if why == "access" else "", code="401")
    monkeypatch.setattr(build, "run", lambda *a, **k: failed)
    monkeypatch.setattr(build, "_network", lambda s, text: None)
    monkeypatch.setattr(build, "_access", lambda s, host, code: "access")
    monkeypatch.setattr(build, "_fix_refused", lambda s: None)
    monkeypatch.setattr(build, "_fix", lambda s, mod, var: SimpleNamespace(
        stop=None, apk=None, why=why, text="the project needs a key only its developer has" if why == "cannot" else ""))
    monkeypatch.setattr(terminal, "is_interactive", lambda: interactive)
    state = State(m, "Cool")
    shown = []

    def nap(seconds):
        p = state.pause
        shown.append((pause.cause_text(p.cause, p.params), pause.then_lines(p.cause, p.params), p.offers))
        state.choose(1 + [messages.t(k) for k in p.offers].index(messages.t(
            "pause.offer_source_only" if pick == "source" else "pause.offer_stop")))

    monkeypatch.setattr(pause, "_nap", nap)
    s = build._Step(m, state, None, Run(), layout.open(m.folder)[1])
    if pick == "stop":
        with pytest.raises(agent_loop.Stopped):
            build._loop(s, ":app", "debug")
        assert build.pending(m, layout.open(m.folder)[1])  # nothing settled: the continue builds it again
    else:
        build._loop(s, ":app", "debug")
        assert layout.open(m.folder)[1]["android_build"]["outcome"] == "source-only"
    asked = [r for r in records.read(m) if r["type"] == "pause"]
    assert bool(asked) == (pick is not None) and len(shown) == len(asked)
    if pick:
        cause, lines, _ = shown[0]
        assert "Android" in cause
        said = " ".join(lines)
        # what failed, in the build's own words: its cause, without Gradle's frame around it
        assert "Could not find com.example:maps-sdk:2.4.1." in said
        assert "What went wrong" not in said and "FAILURE" not in said and "> " not in said
        reason = build.why_text(why, {"text": "the project needs a key only its developer has"})
        # a build that failed with no AI round to fix it: "What failed" says it all, its reason would only repeat it
        assert (reason in said) == (why != "failed") and ("Why it wasn't fixed" in said) == (why != "failed")
        assert messages.t("pause.original_unbuilt.loss") in lines
        assert messages.t("pause.original_unbuilt.saved") in lines  # a fix in the project needs a new migration
