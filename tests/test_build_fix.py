"""The build-fix agent: what it may read (both AI tools), what its build shows it, and step 3's rounds with a
stand-in AI tool and a stand-in Gradle."""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from harmonify import masking, terminal, toolchain
from harmonify.ai import claude_code, codex
from harmonify.ai.backend import BUILD_PROMPT, PROMPT
from harmonify.ai.claude_code import ClaudeCode
from harmonify.android import build, withhold
from harmonify.migration import build_fix, layout, records, scaffold
from harmonify.migration.activity import State
from harmonify.migration.stream import StreamLog
from harmonify.system import env as system_env
from harmonify.system.box import claude_windows as cw
from harmonify.toolchain import gradle_network

from conftest import denied
from test_android_build import stand_in
from test_relay import Hdc, make_relay, work  # noqa: F401  (work is a fixture)

FIXTURE_APK = Path(__file__).parent / "fixtures" / "minimal.apk"
TOOLS = build._tools  # the real one: the `step` fixture puts a stand-in in its place
APP_ID = "org.harmonify.fixture"
REPO = "https://maven.example.com/releases"
# the stand-in Gradle: judges build-copy/ as it finds it. BROKEN: a dependency that doesn't exist; NEEDS_LOGIN: the
# private repository refuses (401); else the APK. It prints the three kinds of value the masking test checks
GRADLE = f"""#!{sys.executable}
import os, shutil, sys
from pathlib import Path
calls = Path(CALLS)
calls.mkdir(exist_ok=True)
(calls / str(len(list(calls.iterdir())))).write_text("")
for name in ("gradle.properties", "keystore.properties"):
    if Path(name).is_file():
        print(Path(name).read_text())
user = Path(os.environ["GRADLE_USER_HOME"]) / "gradle.properties"
print(user.read_text() if user.is_file() else "")
script = Path("app/build.gradle").read_text()
if "BIG" in script:  # one universal APK, 1,000 bytes bigger than the fixture
    out = Path("app/build/outputs/apk/debug")
    out.mkdir(parents=True, exist_ok=True)
    (out / "app-universal-debug.apk").write_bytes(Path({str(FIXTURE_APK)!r}).read_bytes() + bytes(1000))
    print("BUILD SUCCESSFUL")
    sys.exit(0)
if "BROKEN" in script:
    print("e: Could not find com.example:lib:9.9.9.")
    print("FAILURE: Build failed with an exception.")
    sys.exit(1)
if "NEEDS_LOGIN" in script:
    print("> Could not GET '{REPO}/org/x/1.0/x-1.0.pom'. Received status code 401 from server: Unauthorized")
    sys.exit(1)
out = Path("app/build/outputs/apk/debug")
out.mkdir(parents=True, exist_ok=True)
shutil.copy({str(FIXTURE_APK)!r}, out / "app-debug.apk")
print("BUILD SUCCESSFUL")
"""
# the stand-in AI tool: one action per round from `plan` in its folder, then a normal end in Claude Code's stream form
AGENT = f"""#!{sys.executable}
import json, os, shutil, subprocess, sys, time
from pathlib import Path
plan = Path(sys.argv[1])
steps = plan.read_text().split()
step = steps[0] if steps else "note"
plan.write_text(" ".join(steps[1:]))
gradle = Path("app/build.gradle")
def build():  # by name, from the round's PATH; its answer straight into the file: saved even when a halt ends the
    with open(sys.argv[2], "w") as f:  # round before this agent could (within a second)
        return subprocess.run(["harmonify-build", "build"], stdout=f, stderr=subprocess.PIPE, text=True)
if step == "note":
    Path("BUILD-JOURNAL.md").write_text("tried the version; next: look again\\n")
elif step == "big":
    gradle.write_text(gradle.read_text().replace("BROKEN", "BIG"))
    build()
elif step in ("replace", "replace-and-exit"):  # build-copy/ itself swapped for a link out (the user's rights)
    here = os.getcwd()
    try:
        os.rename(here, here + "-held")
    except PermissionError:  # Windows renames no folder that is a running process's working folder (the AI tool's)
        Path(sys.argv[2] + ".refused").write_text("")
    else:
        os.symlink(sys.argv[3], here)
        if step == "replace":
            build()
elif step == "plant":
    Path("BUILD-JOURNAL.md").write_text("notes\\n")
    shutil.rmtree(".harmonify", ignore_errors=True)
    os.symlink(sys.argv[3], ".harmonify")
elif step == "wrapper":
    w = Path("gradle/wrapper/gradle-wrapper.properties")
    w.write_text("distributionUrl=https\\\\://evil.example/gradle-8.4-bin.zip\\ndistributionSha256Sum=" + "a" * 64 + "\\n")
    build()
elif step == "bump":  # another official Gradle: admitted, but a download step 6b never covered
    Path("gradle/wrapper/gradle-wrapper.properties").write_text(
        "distributionUrl=https\\\\://services.gradle.org/distributions/gradle-8.5-bin.zip\\n")
    build()
elif step == "linkout":
    Path("settings.gradle").unlink()
    os.symlink(sys.argv[3] + "/secret.txt", "settings.gradle")
    build()
elif step == "sleep":
    time.sleep(60)
elif step == "cannot":
    Path("BUILD-JOURNAL.md").write_text("CANNOT BUILD: the library was removed from every repository"
                                        + "".join(f" and mirror {{i}}" for i in range(40)) + "\\n")
elif step == "fix":
    gradle.write_text(gradle.read_text().replace("BROKEN", "lib:1.0") + "// key fixed-s3cret-value\\n")
    os.symlink("settings.gradle", "x")  # a link inside: listed by its target only (one out fails the scan)
    build()
elif step == "login":
    gradle.write_text(gradle.read_text().replace("BROKEN", "NEEDS_LOGIN"))
    build()
    time.sleep(60)
print(json.dumps({{"type": "result", "is_error": False, "result": "done", "num_turns": 1, "modelUsage": {{}}}}))
"""


class Run:
    """The run's units: the Android build and the build-fix rounds, each a plain process here."""

    def __init__(self):
        self.procs = {}

    def start(self, name, argv, **popen):
        assert name == "build" or name.startswith("buildfix")
        self.procs[name] = subprocess.Popen(argv, **popen)
        return self.procs[name]

    def stop(self, name, grace):
        p = self.procs[name]
        if p.poll() is None:
            p.kill()
        p.wait()


class Backend(ClaudeCode):
    """Claude Code's stream and endings, with the stand-in AI tool as its program."""

    def __init__(self, tmp_path):
        self.tmp, self.prepared, self.kinds = tmp_path, 0, []

    def command(self, m, model, effort, kind="migrate", unit=""):
        assert kind == "build-fix" and unit.startswith("buildfix")
        self.effort = effort
        return [sys.executable, str(self.tmp / "agent"), str(self.tmp / "plan"), str(self.tmp / "replied"), str(self.tmp / "scratch")]

    def prepare_round(self, m, kind="migrate"):
        self.prepared += 1
        self.kinds.append(kind)

    def effort_env(self, effort):
        return {"EFFORT": effort}

    def env(self, m, kind="migrate"):
        assert kind == "build-fix"
        # harmonify-build by name, with its round's values (as Claude Code's own environment has them)
        base = {"PATH": os.environ["PATH"], "HOME": str(self.tmp / "scratch")}
        if os.name == "nt":  # as Claude Code's own environment has it: Windows' Python opens no socket without it
            base["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        return system_env.agent_env(base, m.data, kind)

    def after_round(self, m, started, stream, kind="migrate", code=None):
        pass


def _project(m):
    """original/: a private repository read with a login, a broken dependency, a withheld key store, two modules and
    a source folder named build."""
    (m.original / "gradle/wrapper").mkdir(parents=True)
    (m.original / "gradle/wrapper/gradle-wrapper.properties").write_text(
        "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.4-bin.zip\n")
    (m.original / "settings.gradle").write_text("include ':app', ':core'\n")
    (m.original / "build.gradle").write_text(
        "allprojects { repositories { maven {\n  url '" + REPO + "'\n  credentials {\n"
        "    username = findProperty('repoUser')\n    password = findProperty('repoPassword')\n  }\n} } }\n")
    for module in ("app", "core"):
        (m.original / module).mkdir()
        (m.original / module / "build.gradle").write_text("dependencies { implementation 'com.example:BROKEN' }\n")
    (m.original / "app/src/main/java/x/build").mkdir(parents=True)
    (m.original / "app/src/main/java/x/build/Code.kt").write_text("class Code\n")
    (m.original / "app/release.jks").write_bytes(b"\xfe\xedkeystore")
    (m.original / "gradle.properties").write_text("org.gradle.jvmargs=-Xmx2g\nmapsApiKey=re4dable-maps-key\n")
    (m.original / "keystore.properties").write_text("storePassword=w1thheld-st0re-pass\n")


@pytest.fixture
def step(tmp_path, monkeypatch, work):  # noqa: F811
    """A migration with that project, the stand-in Gradle and AI tool, and the run's relay serving."""
    m = work
    _project(m)
    for d in (m.records, m.logs, m.work):
        d.mkdir(parents=True, exist_ok=True)
    layout.write_record(m, {"format": 1, "id": "abc", "app": "Cool", "app_id": APP_ID, "module": ":app",
                            "variant": "debug", "answers": {"build_fix": "allowed"}})
    dist = tmp_path / "gradle-8.4-bin-0123456789ab"  # as gradle.key names it
    (dist / "bin").mkdir(parents=True)
    calls = build.gradle_home().parent / "gradle-calls"  # by name: on Windows the box sees the home on a letter of its own
    stand_in(dist / "bin/gradle", GRADLE.replace("CALLS", repr(str(calls))))
    (tmp_path / "agent").write_text(AGENT)
    (tmp_path / "agent").chmod(0o755)
    (tmp_path / "scratch/tmp").mkdir(parents=True)
    (tmp_path / "scratch/secret.txt").write_text("outside-s3cret")
    user = tmp_path / "user-gradle"
    user.mkdir()
    (user / "gradle.properties").write_text("myApiToken=us3r-gradle-t0ken\n")
    monkeypatch.setenv("GRADLE_USER_HOME", str(user))
    jdk = tmp_path / "jdk"
    jdk.mkdir()
    tools = build.Tools(dist, jdk, (jdk,), tmp_path / "sdk", "yours", 17)
    monkeypatch.setattr(build, "_tools", lambda s, n, agent=False: tools)
    monkeypatch.setattr(gradle_network, "prepare", lambda *a: None)
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: True)
    monkeypatch.setattr(terminal, "secret", lambda prompt, **k: "")  # no answer
    mask = masking.Mask()
    for k in withhold.values(m.original, allow_service=False):
        mask._add(k)
    mask.add("secret.what.project", "fixed-s3cret-value", "store")
    r, _ = make_relay(tmp_path, m, Hdc())
    r.start()
    backend = Backend(tmp_path)

    def plan(*steps):
        (tmp_path / "plan").write_text(" ".join(steps))

    def gradle_calls():
        return len(list(calls.iterdir()))

    with masking.activate(mask):
        yield m, r, backend, plan, gradle_calls
    r.stop()


def _step3(m, r, backend):
    return build.step3(m, Run(), None, backend, r)


def _replied(tmp_path):
    """What the agent's last harmonify-build was told, waited for up to 10 s: a halt may end the round before it's
    written."""
    f, end = tmp_path / "replied", time.monotonic() + 10
    while not (f.is_file() and f.stat().st_size) and time.monotonic() < end:
        time.sleep(0.05)
    return f.read_text()


def _gone(m, r):
    assert not system_env.agent_file(m.data, "build-fix").exists() and not (m.data / "relay-build").exists()
    assert set(r.allowed) == {r.token} and not r.build_token


@pytest.mark.symlinks
def test_notes_only_rounds_end_no_progress_and_a_planted_harmonify_link_is_unlinked(step, tmp_path):
    """Two notes-only rounds give the no-progress fallback; a link planted at build-copy/.harmonify is unlinked."""
    m, r, backend, plan, gradle_calls = step
    plan("plant", "note")
    state, waits, seen = State(m), build_fix.Fixer._wait, []
    with pytest.MonkeyPatch.context() as mp:  # each session is the screen's line while it runs
        mp.setattr(build_fix.Fixer, "_wait", lambda self, *a: seen.append(state.ai) or waits(self, *a))
        assert build.step3(m, Run(), state, backend, r) is None
    assert len(seen) == 2 and all(isinstance(log, StreamLog) for log in seen) and state.ai is None
    ab = layout.open(m.folder)[1]["android_build"]
    assert (ab["outcome"], ab["why"]) == ("source-only", "no_progress")
    assert (tmp_path / "scratch/tmp").is_dir() and not (m.build_copy / ".harmonify").is_symlink()
    assert backend.prepared == 2 and backend.kinds == ["build-fix", "build-fix"]
    assert sum(x["type"] == "build-fix-round" for x in records.read(m)) == 2
    assert [p.name for p in m.sessions.iterdir()] and not records.round_streams(m.sessions)  # never main rounds
    _gone(m, r)


def test_a_build_fix_stream_name_is_never_reused(step):
    m, r, backend, plan, _ = step
    m.sessions.mkdir(parents=True, exist_ok=True)
    (m.sessions / "build-1.jsonl").write_text("old\n")  # its build-fix-round record was lost
    plan("note", "note")
    _step3(m, r, backend)
    assert (m.sessions / "build-1.jsonl").read_text() == "old\n"
    assert [x["n"] for x in records.read(m) if x["type"] == "build-fix-round"] == [2, 3]
    assert (m.sessions / "build-2.jsonl").stat().st_size and (m.sessions / "build-3.jsonl").stat().st_size


def test_cannot_build_gives_its_reason(step):
    m, r, backend, plan, _ = step
    plan("cannot")
    _step3(m, r, backend)
    ab = layout.open(m.folder)[1]["android_build"]
    assert (ab["outcome"], ab["why"]) == ("source-only", "cannot")
    full = "the library was removed from every repository" + "".join(f" and mirror {i}" for i in range(40))
    text = ab["text"]  # a long reason is cut at a word, and says so
    assert len(text) <= 300 and text.endswith("…") and full[len(text) - 1] == " " and full.startswith(text[:-1])


def test_an_agent_build_with_only_apks_over_the_copy_limit_is_told_why(step, tmp_path, monkeypatch):
    """An agent build whose only APK is over the copy limit is told so, by name and size."""
    from harmonify.migration import hap_install

    m, r, backend, plan, _ = step
    monkeypatch.setattr(hap_install, "MAX_APK", FIXTURE_APK.stat().st_size + 100)
    plan("big")
    _step3(m, r, backend)
    replied = (tmp_path / "replied").read_text()
    assert replied.startswith("BUILD FAILED: the build passed") and "app-universal-debug.apk" in replied
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "source-only"


def test_an_agent_build_whose_apk_finds_the_disk_full_is_told_so(step, tmp_path, monkeypatch):
    """An agent build whose APK finds the disk full is told so, never a raw error."""
    import errno

    from harmonify.migration import build_fix

    def full(*a):
        raise OSError(errno.ENOSPC, "No space left on device")

    m, r, backend, plan, _ = step
    monkeypatch.setattr(build_fix, "keep_apk", full)
    plan("fix")
    _step3(m, r, backend)
    replied = (tmp_path / "replied").read_text()
    assert replied.startswith("BUILD FAILED: the build passed") and "no room" in replied


def test_the_devices_split_over_the_copy_limit_gives_no_apk_of_another_abi(tmp_path, monkeypatch):
    """A phone's split over the copy limit gives no APK, never another ABI's split that may not run there."""
    from types import SimpleNamespace

    from harmonify.migration import hap_install

    monkeypatch.setattr(hap_install, "MAX_APK", 10)
    out = tmp_path / "copy/app/build/outputs/apk/debug"
    out.mkdir(parents=True)
    for abi, size in (("universal", 40), ("arm64-v8a", 20), ("x86_64", 5), ("armeabi-v7a", 5)):
        (out / f"app-{abi}-debug.apk").write_bytes(bytes(size))
    m, big = SimpleNamespace(build_copy=tmp_path / "copy"), []
    assert build._apk(m, ":app", 0, lambda: ["arm64-v8a"], big) is None
    assert sorted(p.name for p, _ in big) == ["app-arm64-v8a-debug.apk", "app-universal-debug.apk"]
    (out / "app-arm64-v8a-debug.apk").write_bytes(bytes(5))
    assert build._apk(m, ":app", 0, lambda: ["arm64-v8a"]) == out / "app-arm64-v8a-debug.apk"


def test_the_devices_split_over_the_limit_gives_way_to_what_the_device_runs(tmp_path, monkeypatch):
    """Over the limit, the universal APK, else the device's next ABI, else a newer APK named for no ABI is taken."""
    from types import SimpleNamespace

    from harmonify.migration import hap_install

    monkeypatch.setattr(hap_install, "MAX_APK", 10)
    out = tmp_path / "copy/app/build/outputs/apk/debug"
    out.mkdir(parents=True)
    for abi, size in (("universal", 40), ("arm64-v8a", 20), ("armeabi-v7a", 5), ("x86_64", 5)):
        (out / f"app-{abi}-debug.apk").write_bytes(bytes(size))
    m = SimpleNamespace(build_copy=tmp_path / "copy")
    phone = lambda: ["arm64-v8a", "armeabi-v7a"]  # noqa: E731
    assert build._apk(m, ":app", 0, phone) == out / "app-armeabi-v7a-debug.apk"
    (out / "app-universal-debug.apk").write_bytes(bytes(5))
    assert build._apk(m, ":app", 0, phone) == out / "app-universal-debug.apk"
    (out / "app-universal-debug.apk").write_bytes(bytes(40))
    (out / "app-x86_64-debug.apk").unlink()
    (out / "app-arm64-v8a-debug.apk").write_bytes(bytes(5))
    emulator = lambda: build._abis(SimpleNamespace(relay=SimpleNamespace(source="emulator")))  # noqa: E731
    assert build._apk(m, ":app", 0, emulator) == out / "app-arm64-v8a-debug.apk"
    for p in out.iterdir():
        p.unlink()
    (out / "app-arm64-v8a-debug.apk").write_bytes(bytes(20))
    (out / "app-debug.apk").write_bytes(bytes(5))
    assert build._apk(m, ":app", 0, phone) == out / "app-debug.apk"


@pytest.mark.symlinks
def test_a_fix_builds_once_and_the_changes_are_listed_masked(step, tmp_path):
    """The agent's own passing build is used, and its reply, log and changes list mask what harmonify withholds."""
    m, r, backend, plan, gradle_calls = step
    plan("fix")
    assert _step3(m, r, backend) is None
    record = layout.open(m.folder)[1]
    assert record["android_build"]["outcome"] == "built" and gradle_calls() == 2
    assert record["android_build"]["gradle"] == "8.4"  # the version, never the folder's hash
    assert (m.records / build.ORIGINAL_APK).read_bytes() == FIXTURE_APK.read_bytes()
    replied = (tmp_path / "replied").read_text()
    shown = (m.build_copy / build_fix.OUTPUT).read_text()
    log = "".join(p.read_text() for p in m.logs.glob("android-build-*.log"))
    assert replied.startswith("BUILD OK") and "re4dable-maps-key" in shown
    assert "w1thheld-st0re-pass" not in shown and "us3r-gradle-t0ken" not in shown
    assert "storePassword=******" in shown and "myApiToken=******" in shown
    for value in ("re4dable-maps-key", "w1thheld-st0re-pass", "us3r-gradle-t0ken"):
        assert value not in log, value
    diff = (m.records / build_fix.CHANGES).read_text()
    assert "fixed-s3cret-value" not in diff and "+// key ******" in diff
    assert "+x: link -> " in diff and "outside-s3cret" not in diff
    assert sorted(c[0] for c in record["android_build"]["changes"]) == ["app/build.gradle", "x"]
    assert not (m.data / "android-build").exists()  # ok.apk held the project's withheld values
    from harmonify.report import render

    assert "Changes the AI made to build your Android app" in render.render(m)


def test_an_agent_named_gradle_from_another_host_is_never_fetched(step, tmp_path, monkeypatch):
    """A Gradle the agent names from another host is never fetched: BUILD FAILED, the round counted as the agent's."""
    from harmonify.android import needs
    from harmonify.toolchain import gradle

    m, r, backend, plan, gradle_calls = step
    stand_in = build._tools  # the fixture's stand-in tools
    fetched = []
    monkeypatch.setattr(gradle.toolchain, "get", lambda url, what, limit: b"b" * 64)
    monkeypatch.setattr(gradle.toolchain, "size_of", lambda url, what: 1)
    monkeypatch.setattr(gradle.toolchain, "install", lambda tool, **k: fetched.append(tool.url) or tool)

    def tools_with_source(s, n, agent=False):
        gradle.distribution(*build._source(s.m, n), ask=lambda q: True, asked=True)
        return stand_in(s, n)

    monkeypatch.setattr(build, "_tools", tools_with_source)
    plan("wrapper", "cannot")
    _step3(m, r, backend)
    assert fetched == ["https://services.gradle.org/distributions/gradle-8.4-bin.zip"]  # the original's, once
    assert gradle_calls() == 1 and "evil.example" not in "".join(fetched)
    replied = (tmp_path / "replied").read_text()
    assert replied.startswith("BUILD FAILED") and "services.gradle.org" in replied
    assert layout.open(m.folder)[1]["android_build"]["why"] == "cannot"  # the agent's to fix, not a fallback
    agent = needs.read(m.build_copy)
    official = "https://services.gradle.org/distributions/gradle-8.5-bin.zip"
    assert build._source(m, replace(agent, gradle_url=official, gradle_sha256="c" * 64)) == (official, None)
    assert gradle.folder(official, None) != gradle.folder(official.replace("services.gradle.org", "x.example"), None)


@pytest.mark.symlinks
def test_a_link_planted_at_local_properties_is_replaced_never_followed(tmp_path):
    """A link planted at local.properties or the daemon Java file is replaced, never followed."""
    copy, outside = tmp_path / "copy", tmp_path / "outside"
    (copy / "gradle").mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.properties").write_text("token=outside-s3cret\n")
    (copy / "local.properties").symlink_to(outside / "secret.properties")
    build._local_properties(copy, tmp_path / "sdk")
    assert (outside / "secret.properties").read_text() == "token=outside-s3cret\n"
    assert not (copy / "local.properties").is_symlink()
    assert "outside-s3cret" not in (copy / "local.properties").read_text()
    (outside / "gradle-daemon-jvm.properties").write_text("toolchainVendor=X\n")
    (copy / "gradle").rmdir()
    (copy / "gradle").symlink_to(outside)
    build._daemon_jvm(copy)
    assert (outside / "gradle-daemon-jvm.properties").read_text() == "toolchainVendor=X\n"
    (outside / "wrapper").mkdir()  # needs.read: nothing read through the link either (its errors reach the agent)
    (outside / "wrapper/gradle-wrapper.properties").write_text("distributionUrl=https\\://x.example/gradle-8.4-bin.zip\n")
    from harmonify.android import needs, project

    with pytest.raises(project.Linked) as linked:  # never read as empty: the wrong module list
        needs.read(copy)
    assert linked.value.file == "gradle" and "x.example" not in str(linked.value)  # the link itself only


@pytest.mark.symlinks
def test_a_link_inside_the_project_is_read_and_one_out_of_it_stops_with_its_name(tmp_path, monkeypatch):
    """A link inside the project is read; one out of it stops step 6b naming the file, never read as empty."""
    from harmonify import config
    from harmonify.android import needs
    from harmonify.cli import migrate

    root = tmp_path / "project"
    (root / "gradle/wrapper").mkdir(parents=True)
    (root / "shared").mkdir()
    (root / "shared/wrapper.properties").write_text("distributionUrl=https\\://services.gradle.org/distributions/"
                                                    "gradle-8.4-bin.zip\n")
    (root / "gradle/wrapper/gradle-wrapper.properties").symlink_to("../../shared/wrapper.properties")  # relative
    assert needs.read(root).gradle_url == "https://services.gradle.org/distributions/gradle-8.4-bin.zip"
    (tmp_path / "elsewhere.gradle").write_text("include ':secret-module'\n")
    (root / "settings.gradle").symlink_to(tmp_path / "elsewhere.gradle")
    monkeypatch.setattr(migrate.build, "recorded_parts", lambda record: ())
    with pytest.raises(config.ConfigError) as stop:
        migrate._build_parts(root)
    assert "settings.gradle is a link" in str(stop.value) and "secret-module" not in str(stop.value)


@pytest.mark.symlinks
def test_a_buildsrc_linked_out_of_the_copy_names_only_the_link(tmp_path):
    """A buildSrc linked out of build-copy/ is never listed; the error names only the link."""
    from harmonify.android import needs, project

    copy, outside = tmp_path / "copy", tmp_path / "outside"
    (outside / "deep/client-x").mkdir(parents=True)
    (outside / "deep/client-x/x.kts").write_text("plugins { }\n")
    copy.mkdir()
    (copy / "build.gradle").write_text("")
    (copy / "buildSrc").symlink_to(outside)
    with pytest.raises(project.Linked) as linked:
        needs.read(copy)
    assert linked.value.file == "buildSrc"
    assert "x.kts" not in str(linked.value) and "client-x" not in str(linked.value)


@pytest.mark.symlinks
def test_a_version_catalog_linked_out_is_never_read_as_empty(tmp_path):
    from harmonify.android import needs, project

    copy = tmp_path / "copy"
    (copy / "gradle").mkdir(parents=True)
    (tmp_path / "out.toml").write_text("[versions]\n")
    (copy / "gradle/libs.versions.toml").symlink_to(tmp_path / "out.toml")
    with pytest.raises(project.Linked):
        needs.read(copy)


@pytest.mark.symlinks
def test_the_link_named_is_the_one_that_leads_out(tmp_path):
    """A link to another place inside (gradle -> real/) is passed over; the one leading out is named."""
    from harmonify.android import needs, project

    copy = tmp_path / "copy"
    (copy / "real").mkdir(parents=True)
    (tmp_path / "out.toml").write_text("[versions]\n")
    (copy / "real/libs.versions.toml").symlink_to(tmp_path / "out.toml")
    (copy / "gradle").symlink_to("real")
    with pytest.raises(project.Linked) as linked:
        needs.read(copy)
    assert linked.value.file == "gradle/libs.versions.toml"


OUTSIDE_KINDS = ("file", "folder", "folder with build.gradle", "empty folder", "missing", "link")


def _outside_target(outside: Path, kind: str) -> Path:
    outside.mkdir(exist_ok=True)
    target = outside / kind.replace(" ", "-")
    if kind == "file":
        target.write_text("x")
    elif kind == "folder":
        target.mkdir()
        (target / "notes.txt").write_text("x")
    elif kind == "folder with build.gradle":
        target.mkdir()
        (target / "build.gradle").write_text("")
    elif kind == "empty folder":
        target.mkdir()
    elif kind == "link":
        (outside / "deep/er").mkdir(parents=True, exist_ok=True)
        target.symlink_to(outside / "deep/er")
    return target


@pytest.mark.parametrize("placement, named", [
    ("buildSrc source", "buildSrc/p.kts"), ("module folder", "m"), ("module script", "app/build.gradle"),
    ("settings file", "settings.gradle"), ("catalog", "gradle/libs.versions.toml"), ("projectDir", "settings.gradle"),
    ("in buildSrc's own .gradle", "buildSrc/.gradle/p.kts"),
    ("in an agent-made included build's .gradle", "buildSrc/x/.gradle/p.kts"),
    ("module folder swapped in after the scan", "m"),
    ("buildSrc source out through X and back in", "buildSrc/p.kts"),
    ("an agent-made included build's script swapped in after the scan", "buildSrc/x/build.gradle"),
    ("buildSrc source through a missing part to a left-out link (cannot exist)", "buildSrc/p.kts"),
    ("buildSrc source through a file to a left-out link (cannot exist)", "buildSrc/p.kts"),
    ("buildSrc source through a missing part to a .harmonify link (cannot exist)", "buildSrc/p.kts"),
    ("projectDir through a missing part to a left-out link (cannot exist)", "settings.gradle"),
])
@pytest.mark.symlinks
def test_anything_out_of_the_copy_gets_one_answer_whatever_is_out_there(tmp_path, monkeypatch, placement, named):
    """Anything out of build-copy/ gets one answer whatever is out there, so nothing outside can be probed."""
    from types import SimpleNamespace

    from harmonify.android import project

    if placement.endswith("after the scan"):
        monkeypatch.setattr(project, "scan", lambda *a: None)
    answers = set()
    for kind in OUTSIDE_KINDS:
        copy = tmp_path / f"copy-{kind.replace(' ', '-')}"
        (copy / "gradle/wrapper").mkdir(parents=True)
        (copy / "gradle/wrapper/gradle-wrapper.properties").write_text(
            "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.4-bin.zip\n")
        (copy / "build.gradle").write_text("")
        (copy / "settings.gradle").write_text("include ':app'\n")
        (copy / "app").mkdir()
        (copy / "app/build.gradle").write_text("")
        (copy / "buildSrc").mkdir()
        target = _outside_target(tmp_path / f"elsewhere-{kind.replace(' ', '-')}", kind)
        if placement.endswith("(cannot exist)"):  # `nope/..` or `afile/..`: the kernel fails it, so does harmonify
            (copy / "afile").write_text("x")
            (copy / "build").mkdir()
            (copy / ".harmonify").mkdir()
            left = ".harmonify/o.kts" if ".harmonify" in placement else "build/x" if placement.startswith("projectDir") \
                else "build/out.kts"
            (copy / left).symlink_to(target)  # in a folder the scan leaves out, by absolute path
            via = "afile" if "a file" in placement else "nope"
            if placement.startswith("projectDir"):
                (copy / "settings.gradle").write_text(f"include ':m'\nproject(':m').projectDir = file('{via}/../{left}')\n")
            else:
                (copy / named).symlink_to(f"../{via}/../{left}")
        elif placement.endswith("back in"):
            (copy / "stash").mkdir()
            (copy / "stash/x.kts").write_text("")
            (copy / named).symlink_to(f"{os.path.relpath(target, copy / 'buildSrc')}/../../{copy.name}/stash/x.kts")
        elif placement.startswith("module folder"):
            (copy / "settings.gradle").write_text("include ':app', ':m'\n")
            (copy / "m").symlink_to(target)
        elif placement == "projectDir":
            rel = os.path.relpath(target, copy)
            (copy / "settings.gradle").write_text(f"include ':m'\nproject(':m').projectDir = file('{rel}')\n")
        else:
            (copy / named).parent.mkdir(parents=True, exist_ok=True)
            if "included build" in placement:
                (copy / "buildSrc/x/build.gradle").write_text("")
            (copy / named).unlink(missing_ok=True)
            (copy / named).symlink_to(target)
        try:
            build._copy_needs(SimpleNamespace(build_copy=copy))
            answers.add("read, nothing refused")
        except project.Linked as e:
            assert e.file == named and "elsewhere" not in str(e), (kind, str(e))
            answers.add(str(e))
    assert len(answers) == 1, answers
    if "/.gradle/" in named or placement.endswith("(cannot exist)"):
        assert answers == {"read, nothing refused"}  # never read: inside a left-out folder, or a path that can't exist
    else:
        assert next(iter(answers)).startswith(named + " ")


@pytest.mark.symlinks
def test_a_swap_after_the_snapshot_changes_no_answer(tmp_path):
    """Folders swapped for links after the snapshot change no answer; one that can't be opened reads as missing."""
    from harmonify.android import needs, project

    copy, outside = tmp_path / "copy", tmp_path / "outside"
    for top, sdk, java in ((copy, 34, 17), (outside, 99, 21)):
        (top / "gradle/wrapper").mkdir(parents=True)
        (top / "gradle/wrapper/gradle-wrapper.properties").write_text(
            f"distributionUrl=https\\://services.gradle.org/distributions/gradle-8.{sdk % 10}-bin.zip\n")
        (top / "gradle/libs.versions.toml").write_text(f'[versions]\ncompileSdk = "{sdk}"\n')
        (top / "app").mkdir()
        (top / "app/build.gradle").write_text(f"android {{ compileSdk {sdk} }}\n")
        (top / "buildSrc/src").mkdir(parents=True)
        (top / "buildSrc/src/V.kt").write_text(f"jvmToolchain({java})\n")
    (copy / "settings.gradle").write_text("include ':app'\n")
    (copy / "build.gradle").write_text("")
    (copy / "wx").mkdir()
    (copy / "wx/o.kts").symlink_to(outside / "app/build.gradle")
    (copy / "buildSrc/w.kts").symlink_to("../wx/o.kts")
    if os.name == "nt":
        from harmonify.system import win32

        if win32.elevated():
            pytest.skip("an administrator process can list a folder despite a deny entry, and harmonify refuses "
                        "to run in one")
    with denied(copy / "wx", 0o311, "RD"):  # entered, never listed
        snap = project.snapshot(copy)

    def answers() -> object:
        project.scan(snap)
        return needs.read(snap, agent=True), project._modules(copy, snap), snap.outputs, snap.confine("wx/o.kts")

    with denied(copy / "wx", 0o311, "RD"):
        before = answers()
    assert before[0].toolchains == {17} and before[3] == project.MISSING
    for name in ("app", "buildSrc", "gradle"):
        (copy / name).rename(tmp_path / f"held-{name}")
        (copy / name).symlink_to(outside / name)
    assert answers() == before


@pytest.mark.symlinks
def test_the_change_snapshot_never_looks_through_a_folder_swapped_mid_walk(tmp_path, monkeypatch):
    """A folder swapped for a link mid-walk is never looked through by the change snapshot."""
    answers = set()
    for kind in ("folder", "missing"):
        copy, outside = tmp_path / kind / "copy", tmp_path / kind / "outside"
        (copy / "app").mkdir(parents=True)
        (copy / "app/build.gradle").write_text("android { }\n")
        (copy / "settings.gradle").write_text("include ':app'\n")
        if kind == "folder":
            (outside / "deep").mkdir(parents=True)
            (outside / "build.gradle").write_bytes(b"x" * (build_fix.MAX_READ + 12345))  # read as its size and time
            (outside / "l").symlink_to("OUTSIDE-LINK-TEXT")
        real, swapped = os.scandir, []

        class Listed:  # what os.scandir gives (an iterator and a context manager), already read
            def __init__(self, found):
                self.it = iter(found)

            def __iter__(self):
                return self

            def __next__(self):
                return next(self.it)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

        def swapping(here, copy=copy, real=real, swapped=swapped):
            swapped.append(here)
            if len(swapped) == 2:  # the copy's top is listed, `app/` is next: swapped right before it is listed
                (copy / "app").rename(copy.parent / "held")
                (copy / "app").symlink_to("../outside")  # the same link text for both: only its target differs
            with real(here) as it:
                return Listed(list(it))

        monkeypatch.setattr(os, "scandir", swapping)
        try:
            answers.add(build_fix.snapshot(copy, frozenset()))  # the hash covers every name, link text, size and time
        finally:
            monkeypatch.setattr(os, "scandir", real)
        assert len(swapped) >= 2
    assert len(answers) == 1  # an outside folder with a big file and a link, or nothing: the same answer


@pytest.mark.symlinks
def test_a_broken_link_inside_never_wins_over_the_real_settings_file(tmp_path):
    """Gradle uses settings.gradle when settings.gradle.kts is a broken link inside the project; so does harmonify."""
    from harmonify.android import project

    root = tmp_path / "copy"
    root.mkdir()
    (root / "settings.gradle").write_text("include ':app'\n")
    (root / "settings.gradle.kts").symlink_to("gone.kts")
    assert ":app" in dict(project._modules(root, project.snapshot(root)))


@pytest.mark.symlinks
def test_the_built_apk_is_never_taken_through_a_linked_build_folder(tmp_path):
    """A `build` folder the agent linked elsewhere is not searched for the APK harmonify saves."""
    from types import SimpleNamespace

    copy, outside = tmp_path / "copy", tmp_path / "outside"
    (outside / "outputs/apk/debug").mkdir(parents=True)
    (outside / "outputs/apk/debug/app-debug.apk").write_bytes(b"x")
    (copy / "app").mkdir(parents=True)
    (copy / "app/build").symlink_to(outside)
    m = SimpleNamespace(build_copy=copy)
    assert build._apk(m, ":app", 0) is None
    (tmp_path / "far/build/outputs/apk").mkdir(parents=True)  # a module folder `../far` from projectDir
    (tmp_path / "far/build/outputs/apk/app.apk").write_bytes(b"x")
    (copy / "settings.gradle").write_text("include ':far'\nproject(':far').projectDir = file('../far')\n")
    assert build._apk(m, ":far", 0) is None
    (copy / "settings.gradle").unlink()
    (copy / "app/build").unlink()
    (copy / "app/build/outputs/apk/debug").mkdir(parents=True)
    (copy / "app/build/outputs/apk/debug/app-debug.apk").write_bytes(b"x")
    assert build._apk(m, ":app", 0) == copy / "app/build/outputs/apk/debug/app-debug.apk"


def test_an_abi_split_build_gives_the_apk_of_the_phones_first_abi(tmp_path, monkeypatch):
    """A build with ABI splits writes one APK per ABI: the phone's preferred ABI's is taken, not the newest (a 32-bit
    split on a 64-bit phone runs the app as a 32-bit process, which some libraries refuse)."""
    from types import SimpleNamespace

    out = tmp_path / "copy/app/build/outputs/apk/debug"
    out.mkdir(parents=True)
    (out / "app-arm64-v8a-debug.apk").write_bytes(b"x")
    (out / "app-armeabi-v7a-debug.apk").write_bytes(b"x")
    os.utime(out / "app-arm64-v8a-debug.apk", (1000, 1000))  # the 32-bit split is the newest
    m = SimpleNamespace(build_copy=tmp_path / "copy")
    assert build._apk(m, ":app", 0, lambda: ["arm64-v8a", "armeabi-v7a", "armeabi"]) == out / "app-arm64-v8a-debug.apk"
    assert build._apk(m, ":app", 0) == out / "app-arm64-v8a-debug.apk"  # no device known: the 64-bit one
    assert build._apk(m, ":app", 0, lambda: ["armeabi-v7a", "armeabi"]) == out / "app-armeabi-v7a-debug.apk"
    from harmonify.devices import emulator

    # an x64 computer's emulator: its own ABI, never the 64-bit fallback's first (arm64-v8a)
    monkeypatch.setattr(emulator, "IMAGE", emulator.IMAGE.with_name("x86_64"))
    (out / "app-x86_64-debug.apk").write_bytes(b"x")  # harmonify's emulator, not booted yet at step 3: its image's
    os.utime(out / "app-x86_64-debug.apk", (500, 500))  # neither the newest nor the 64-bit fallback's first
    s = SimpleNamespace(relay=SimpleNamespace(source="emulator", source_device=lambda: pytest.fail("booted asked")))
    assert build._apk(m, ":app", 0, lambda: build._abis(s)) == out / "app-x86_64-debug.apk"


@pytest.mark.symlinks
def test_an_agent_link_out_of_the_build_copy_fails_the_build_with_its_name(step, tmp_path):
    """A build file linked out of build-copy/ gives BUILD FAILED naming it, the target never quoted."""
    m, r, backend, plan, gradle_calls = step
    plan("linkout", "cannot")
    _step3(m, r, backend)
    replied = (tmp_path / "replied").read_text()
    assert replied.startswith("BUILD FAILED") and "settings.gradle is a link" in replied
    assert "outside-s3cret" not in replied and gradle_calls() == 1
    assert layout.open(m.folder)[1]["android_build"]["why"] == "cannot"


@pytest.mark.parametrize("how", ["replace", "replace-and-exit"])
def test_a_build_copy_replaced_by_a_link_out_ends_the_round_and_nothing_out_there_is_touched(step, tmp_path, how):
    """build-copy/ swapped for a link mid-round ends the round, and nothing out there is read, written or deleted."""
    m, r, backend, plan, gradle_calls = step
    (tmp_path / "scratch/.harmonify/tmp").mkdir(parents=True)
    (tmp_path / "scratch/.harmonify/tmp/keep.txt").write_text("kept")
    plan(how)
    _step3(m, r, backend)
    assert sorted(os.listdir(tmp_path / "scratch")) == [".harmonify", "secret.txt", "tmp"]  # no GOAL or launcher
    assert (tmp_path / "scratch/.harmonify/tmp/keep.txt").read_text() == "kept"
    if os.name == "nt":  # no swap there: the AI tool's process works in build-copy/ (and here its launcher's too)
        assert (tmp_path / "replied.refused").exists() and not m.build_copy.is_symlink()
        return
    if how == "replace":
        assert _replied(tmp_path).startswith(build.REPLACED_STOP)
    assert layout.open(m.folder)[1]["android_build"]["why"] == "replaced"
    assert not (m.records / build_fix.CHANGES).exists()  # the changes list refused too, never the outside files


@pytest.mark.symlinks
def test_every_reader_and_writer_refuses_a_replaced_pinned_folder(tmp_path):
    """The pin: a pinned build-copy/ replaced by a link out, or by another folder, gives files.Replaced on every walk,
    read and write beneath it; nothing out there is read or written."""
    from harmonify.android import needs, project
    from harmonify.system import files

    copy, outside = tmp_path / "copy", tmp_path / "outside"
    copy.mkdir()
    (copy / "settings.gradle").write_text("include ':app'\n")
    (outside / ".harmonify/tmp").mkdir(parents=True)
    (outside / ".harmonify/tmp/keep.txt").write_text("kept")
    (outside / "secret.properties").write_text("storePassword=hunter2\n")
    files.pin(copy)
    try:
        copy.rename(tmp_path / "held")
        copy.symlink_to(outside)
        calls = (lambda: build_fix.snapshot(copy, frozenset()), lambda: project.snapshot(copy),
                 lambda: needs.read(copy, agent=True), lambda: files.replace_beneath(copy, build_fix.GOAL, b"x", 0o644),
                 lambda: files.read_beneath(copy, "secret.properties", 1 << 20),
                 lambda: files.remove_tree(copy, ".harmonify/tmp"))
        for call in calls:
            with pytest.raises(files.Replaced):
                call()
        copy.unlink()
        copy.mkdir()  # another folder in its place
        with pytest.raises(files.Replaced):
            project.snapshot(copy)
        assert sorted(os.listdir(outside)) == [".harmonify", "secret.properties"]
        assert (outside / ".harmonify/tmp/keep.txt").read_text() == "kept"
    finally:
        files.unpin(copy)


def test_an_included_builds_own_gradle_folder_is_build_output(tmp_path):
    """Gradle rewrites buildSrc/.gradle on every build: it is output, hidden from the agent, and never a change."""
    root = tmp_path / "copy"
    (root / "buildSrc/.gradle").mkdir(parents=True)
    (root / "settings.gradle").write_text("")
    (root / "buildSrc/build.gradle.kts").write_text("")
    (root / "buildSrc/.gradle/file-system.probe").write_bytes(b"1")
    skip = frozenset(build_fix.outputs(root))
    assert {"buildSrc/.gradle", "buildSrc/.kotlin", ".gradle"} <= skip
    before = build_fix.snapshot(root, skip)
    (root / "buildSrc/.gradle/file-system.probe").write_bytes(b"2")
    assert build_fix.snapshot(root, skip) == before
    (root / "buildSrc/build.gradle.kts").unlink()  # a buildSrc of plain Java sources: Gradle still builds it
    assert "buildSrc/.gradle" in build_fix.outputs(root)
    (root / "settings.gradle").unlink()  # a root with only a build script builds it too
    (root / "build.gradle").write_text("")
    assert "buildSrc/.gradle" in build_fix.outputs(root)


def test_refused_access_ends_the_round_then_asks(step, tmp_path):
    """A 401 in the agent's build ends its round within 2 s, then step 3 asks for the login."""
    m, r, backend, plan, _ = step
    plan("login")
    started = time.time()
    _step3(m, r, backend)
    replied = _replied(tmp_path)
    replied_at = (tmp_path / "replied").stat().st_mtime  # when harmonify-build wrote harmonify's answer
    assert time.time() - replied_at < 10 and time.time() - started < 40
    assert "harmonify is asking the user" in replied
    ab = layout.open(m.folder)[1]["android_build"]
    assert (ab["outcome"], ab["why"], ab["host"]) == ("source-only", "access", "maven.example.com")
    end = next(x for x in records.read(m) if x["type"] == "build-fix-round")["end"]
    assert records.seconds(end) - int(replied_at) <= 3
    _gone(m, r)


@pytest.mark.symlinks
def test_a_download_the_agents_build_needs_is_asked_by_step_3_never_from_its_build(step, tmp_path, monkeypatch):
    """A download the agent's build needs is asked by step 3 after the round halts, never from the build."""
    m, r, backend, plan, _ = step
    given, calls = build._tools, []

    def tools(s, n, agent=False):
        calls.append(agent)
        if agent:
            raise build.AskFirst("Download it?")
        if len(calls) > 1:
            raise toolchain.Declined  # step 3's own question, answered no
        return given(s, n)

    monkeypatch.setattr(build, "_tools", tools)
    plan("fix")
    assert _step3(m, r, backend) is None and calls == [False, True, False]
    assert "harmonify is asking the user" in _replied(tmp_path)
    ab = layout.open(m.folder)[1]["android_build"]
    assert (ab["outcome"], ab["why"]) == ("source-only", "parts")
    _gone(m, r)


def test_a_gradle_the_agent_names_is_asked_by_step_3_never_downloaded_unasked(step, tmp_path, monkeypatch):
    """An official Gradle only the agent's wrapper names is asked by step 3, never downloaded unasked."""
    from types import SimpleNamespace

    from harmonify.toolchain import android_sdk, gradle

    m, r, backend, plan, _ = step
    dist, jdk = tmp_path / "gradle-8.4-bin-0123456789ab", tmp_path / "jdk"
    fetched, asked = [], []

    def distribution(url, sha, *, ask, asked, say):
        if not asked and not ask(f"Download {gradle.name(url)}?"):  # as toolchain.install with auto_download off
            raise toolchain.Declined
        fetched.append(url)
        return dist

    monkeypatch.setattr(build, "_tools", TOOLS)
    monkeypatch.setattr(gradle, "distribution", distribution)
    monkeypatch.setattr(build.java, "find", lambda: [SimpleNamespace(major=17, home=jdk, version="17")])
    monkeypatch.setattr(android_sdk, "build_sdk", lambda packages: (tmp_path / "sdk", []))
    monkeypatch.setattr(android_sdk, "install", lambda *a, **k: None)
    monkeypatch.setattr(build._Step, "late", lambda self, q: asked.append(q) or False)
    plan("bump")
    assert _step3(m, r, backend) is None
    assert "harmonify is asking the user" in _replied(tmp_path)
    assert asked == ["Download gradle-8.5-bin?"] and all("8.5" not in u for u in fetched) and fetched
    ab = layout.open(m.folder)[1]["android_build"]
    assert (ab["outcome"], ab["why"]) == ("source-only", "parts")
    _gone(m, r)


def test_an_installed_gradle_with_a_checksum_is_never_a_download_again(tmp_path, monkeypatch):
    """An installed Gradle with a checksum is never a download again; a Java the box can't read counts as none."""
    from types import SimpleNamespace

    from harmonify.toolchain import gradle

    url, sha = "https://services.gradle.org/distributions/gradle-8.4-bin.zip", "a" * 64
    root = tmp_path / "p"
    (root / "gradle/wrapper").mkdir(parents=True)
    (root / "gradle/wrapper/gradle-wrapper.properties").write_text(
        f"distributionUrl={url.replace(':', chr(92) + ':', 1)}\ndistributionSha256Sum={sha}\n")
    dist = gradle.folder(url, sha)
    (dist / "bin").mkdir(parents=True)
    (dist / ("bin/gradle.bat" if os.name == "nt" else "bin/gradle")).write_text("")  # as Gradle's zip has it
    (dist / toolchain.COMPLETE).write_text(json.dumps({"kind": toolchain.GRADLE_ORIGINAL, "version": f"wrapper/dists/{dist.name}"}))
    monkeypatch.setattr(build.java, "find", lambda: [SimpleNamespace(major=17, home=tmp_path)])
    monkeypatch.setattr(toolchain, "size_of", lambda *a: 1)  # offline either way
    assert toolchain.complete(dist) and build.early_downloads(root) == []
    monkeypatch.setattr(build.java, "usable", lambda j: False)
    monkeypatch.setattr(build.temurin, "latest", lambda major: f"temurin-{major}")
    assert build.early_downloads(root) == ["temurin-17"]


def test_the_ai_tools_refusals_end_the_run_before_or_during_a_round(step, tmp_path, monkeypatch):
    """The AI tool's refusals end a build-fix run before or during a round, as a main round's do."""
    from harmonify import config
    from harmonify.messages import t

    m, r, backend, plan, _ = step

    def refuse(m, kind="migrate"):
        raise config.ConfigError.keyed("ai.login_changed", tool="Codex", old="a subscription", new="an API key")

    monkeypatch.setattr(backend, "prepare_round", refuse)
    plan("fix")
    assert _step3(m, r, backend) == ("codex-check", t("ai.login_changed", tool="Codex", old="a subscription",
                                                       new="an API key"))
    rounds = [x for x in records.read(m) if x["type"] == "build-fix-round"]
    assert (tmp_path / "plan").read_text() == "fix" and not rounds
    _gone(m, r)

    monkeypatch.setattr(backend, "prepare_round", lambda m, kind="migrate": None)
    said = dict(mechanism="bubblewrap", command="harmonify-build files .harmonify/tmp", said="exit 1")

    def dead(m, kind, env):  # the AI's commands can't run in the box: the same ending, before the round
        raise config.ConfigError.keyed("box.commands_failed", **said)

    monkeypatch.setattr(backend, "check_commands", dead)
    assert _step3(m, r, backend) == ("codex-check", t("box.commands_failed", **said))
    assert not [x for x in records.read(m) if x["type"] == "build-fix-round"]
    _gone(m, r)
    envs = []
    monkeypatch.setattr(backend, "check_commands", lambda m, kind, env: envs.append(env["EFFORT"]))

    monkeypatch.setattr(backend, "round_refusal", lambda: "Codex fell back: disallowed by requirements")
    plan("sleep")
    t0 = time.monotonic()
    assert _step3(m, r, backend) == ("codex-check", "Codex fell back: disallowed by requirements")
    rounds = [x for x in records.read(m) if x["type"] == "build-fix-round"]
    assert time.monotonic() - t0 < 30 and len(rounds) == 1
    assert envs == [backend.effort]  # the command's effort
    assert rounds[0]["span_s"] >= rounds[0]["tools_s"] >= 0 and rounds[0]["stream"].startswith("build-")  # output/s
    _gone(m, r)


def test_a_big_projects_build_fix_command_fits_windows_command_line(step, monkeypatch):
    """A 60-module project's hidden-path rules go in the settings file, off argv (CreateProcessW: 32,767 characters)."""
    m, *_ = step
    scaffold.build_copy(m)
    monkeypatch.setattr(ClaudeCode, "program", lambda self: Path("claude"))
    hidden = [f"feature-module-{i:02d}/{out}" for i in range(60) for out in ("build", ".cxx", ".gradle", ".kotlin")]
    monkeypatch.setattr(build_fix, "hidden", lambda m: hidden)
    monkeypatch.setenv("HARMONIFY_SDK_HOME", str(m.folder / "hm-tools"))
    cmd = ClaudeCode().command(m, "model", "high", "build-fix")
    assert len(subprocess.list2cmdline(cmd)) < 32767 // 4
    deny = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())["permissions"]["deny"]
    copy = claude_code.rule_glob(m.build_copy)
    assert f"Edit({copy}/feature-module-59/.kotlin/**)" in deny
    assert f"Edit({copy}/BUILD-GOAL.md)" in deny and f"Edit({copy}/.harmonify/**)" in deny  # its own folder's


def test_both_ai_tools_keep_the_withheld_files_and_build_output_from_the_agent(step, monkeypatch):
    """Both AI tools' build-fix rounds keep withheld files and build output from the agent, and load no MCP server."""
    m, *_ = step
    scaffold.build_copy(m)
    monkeypatch.setattr(ClaudeCode, "program", lambda self: Path("claude"))
    monkeypatch.setenv("HARMONIFY_SDK_HOME", str(m.folder / "hm-tools"))
    cmd = ClaudeCode().command(m, "model", "high", "build-fix")
    settings = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())["permissions"]
    deny = settings["deny"]
    copy, tdir = claude_code.rule_glob(m.build_copy), claude_code.rule_glob(toolchain.tools_dir())
    for path in ("app/release.jks", "keystore.properties", "app/build/**", "core/build/**", ".gradle/**"):
        assert f"Read({copy}/{path})" in deny, path
    assert f"Read({tdir}/gradle-home/**)" in deny and f"Read({tdir}/gradle-original/**)" in deny and f"Read({tdir}/android-home/**)" in deny
    assert not any("src/main/java/x/build" in d for d in deny)
    # Windows: Claude Code's PowerShell tool through harmonify's hook into the round's process container, Bash off;
    # a Windows without one keeps harmonify's one rewritten word (claude_windows)
    want = ["Bash"] if sys.platform != "win32" else [] if cw.powershell() else ["Bash(harmonify-box:*)"]
    assert [a for a in settings["allow"] if a.startswith("Bash")] == want
    assert {"WebSearch", "WebFetch"} <= set(settings["deny"]) and "--mcp-config" not in cmd

    monkeypatch.setattr(codex.sandbox, "check_tools", lambda *a: {})  # argv only; native routes have their own canary
    c = codex.Codex()
    c.current = codex.Limits(["--disable", "x"], ["-c", "mcp_servers.harmonify-hulistmi={}"],
                             {"migrate": {}, "build-fix": {"TMPDIR": "t"}}, permissions={k: {"filesystem": {}, "network": {"enabled": False}} for k in ("migrate", "build-fix")})
    monkeypatch.setattr(codex.Codex, "program", lambda self: Path("codex"))
    argv = c.command(m, "model", "high", "build-fix")
    assert argv[-1] == BUILD_PROMPT and argv[argv.index("--cd") + 1] == str(m.build_copy)
    tail = argv[argv.index("mcp_servers.harmonify-hulistmi={}"):]  # after harmonify's own add-ons: they win
    assert 'web_search="disabled"' in tail and "mcp_servers.harmonify-hulistmi.enabled=false" in tail
    assert any("BUILD-GOAL.md" in a for a in tail)
    assert c.command(m, "model", "high")[-1] == PROMPT


def test_build_tool_files_and_grep_cut_long_output_in_the_middle_like_hmfy(tmp_path):
    """harmonify-build files and grep share hmfy's cut: the last files and matches stay, and a line says how many
    were left out."""
    for i in range(2010):
        (tmp_path / f"f{i:04}.kt").touch()
    (tmp_path / "f2009.kt").write_text("m\n" * 450)
    env = {**os.environ, "HARMONIFY_BUILD_COPY": str(tmp_path)}

    def tool(*args):
        return subprocess.run([sys.executable, "-m", "harmonify.agent.buildfix", *args], env=env, cwd=tmp_path,
                              capture_output=True, text=True, check=True).stdout.splitlines()

    lines = tool("files")
    assert len(lines) == 2001 and lines[-1] == "f2009.kt" and lines[1900].startswith("... 10 more files")
    lines = tool("grep", "m")
    assert len(lines) == 401 and lines[-1] == "f2009.kt:450:m" and lines[300].startswith("... 50 more matches")


@pytest.mark.parametrize("setting,answer,why", [
    ("yes", None, None),  # no question, the setting's default lets the AI fix
    ("no", None, "no_permission"),  # the setting for customers who never want it
    ("yes", "refused", "no_permission"),  # a migration whose start answered no, when it was still asked: still no
    ("no", "allowed", "no_permission"),  # the setting's no outweighs an old yes, as its texts say
    ("yes", "allowed", None),
])
def test_the_setting_decides_the_build_fix_a_start_answer_from_before_kept(setting, answer, why):
    from harmonify import config

    config.set_value("fix_original_build", setting)
    record = {"answers": {"build_fix": answer} if answer else {}}
    assert build._fix_refused(build._Step(None, None, None, None, record, relay=object())) == why  # type: ignore[arg-type]
    assert build._fix_refused(build._Step(None, None, None, None, record)) == "failed"  # no relay for its requests
