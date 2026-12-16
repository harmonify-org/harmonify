"""Step 3 for an iOS app: xcodebuild builds the original for the Simulator from build-copy/. A stand-in xcodebuild
records what it was given and, like the real one, leaves the .app behind even when the build fails."""

import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify import config
from harmonify.android import build
from harmonify.android.project import Project, Variant
from harmonify.ios import build as ios_build
from harmonify.ios import project
from harmonify.messages import t
from harmonify.migration import build_fix, layout, scaffold
from harmonify.system import files
from harmonify.toolchain import xcode
from test_android_build import Run, stand_in
from test_wiring import tools_config

APP_ID = "com.niazoff.Weather"
XCODEBUILD = f"""#!{sys.executable}
import json, os, plistlib, sys
from pathlib import Path
calls = Path(CALLS)
dd = Path(sys.argv[sys.argv.index("-derivedDataPath") + 1])
if "-showBuildSettings" in sys.argv:  # the targets' settings the test wrote (DD: this build's DerivedData)
    settings = calls / "settings"
    text = settings.read_text(encoding="utf-8").replace("DD", str(dd)) if settings.is_file() else ""
    if text.startswith("artifact:"):
        import re
        url = text[len("artifact:"):]
        key = re.sub(r"[^A-Za-z0-9_]", "_", url)
        archive = Path(sys.argv[sys.argv.index("-packageCachePath") + 1]) / "artifacts" / key
        if not archive.is_file():
            print(f"failed downloading '{{url}}' which is required by binary target 'Sparkle': downloadError('DNS')")
            sys.exit(65)
        if archive.read_bytes() != b"archive":
            print("xcodebuild: error: binary artifact checksum does not match its manifest")
            sys.exit(65)
        text = ""
    print(text)
    sys.exit(65 if text.startswith("xcodebuild: error:") else 0)
plan = calls / "plan"
steps = plan.read_text().split() if plan.is_file() else []
step, rest = (steps[0], steps[1:]) if steps else ("ok", [])
plan.write_text(" ".join(rest))
if step.startswith("boxed-"):  # what xcodebuild prints only in macOS's box, as NSLog starts its lines
    import time
    for line in BOXED:
        print(time.strftime("%Y-%m-%d %H:%M:%S") + f".123 xcodebuild[{{os.getpid()}}:4242] " + line)
    step = step[len("boxed-"):]
n = len(list(calls.glob("call-*.json")))
(calls / f"call-{{n}}.json").write_text(json.dumps({{"argv": sys.argv, "cwd": os.getcwd(),
                                                    "developer": os.environ.get("DEVELOPER_DIR"),
                                                    "mise": os.environ.get("MISE_TRUSTED_CONFIG_PATHS")}}))
if step == "needs-packages" and not (dd / "SourcePackages/artifacts/sparkle").is_dir():  # the box can't download it
    print("xcodebuild: error: Could not resolve package dependencies:")
    print("  failed downloading 'https://dl.example/Sparkle.zip' which is required by binary target 'Sparkle': "
          "downloadError(\\"A server with the specified hostname could not be found.\\")")
    sys.exit(74)
name = "WeatherApp" if step == "renamed" else "Weather"  # a product renamed since an earlier build
# the project's own products folder (the test's "own"), unless the build line moves the app's
moved = [a.split("=", 1)[1] for a in sys.argv if a.startswith("HARMONIFY_PRODUCTS_Weather=")]
own = calls / "own"
folder = Path(moved[0]) if moved else Path(own.read_text()) if own.is_file() else dd / "Build/Products/Debug-iphonesimulator"
app = folder / f"{{name}}.app"
app.mkdir(parents=True, exist_ok=True)
(app / "Info.plist").write_bytes(plistlib.dumps({{"CFBundleIdentifier": "{APP_ID}"}}, fmt=plistlib.FMT_BINARY))
(app / name).write_text("binary")
if step == "writes":  # Xcode's own files in the project it builds
    for rel in XCODE_OWN:
        Path(rel).parent.mkdir(parents=True, exist_ok=True)
        Path(rel).write_text("xcode")
if step in ("blocked", "nodns"):  # Xcode 27.2's own words for a package host it can't reach (IceCubesApp)
    print("xcodebuild: error: Could not resolve package dependencies:")
    if step == "blocked":  # the connection times out
        print("  Failed to clone repository https://github.com/Dimillian/EmojiText:")
        print("    Cloning into bare repository '/b/dd/SourcePackages/repositories/EmojiText-b75ea0a6'...")
        print("    fatal: unable to access 'https://github.com/Dimillian/EmojiText/': Failed to connect to github.com "
              "port 443 after 75002 ms: Couldn't connect to server")
    else:  # its name doesn't resolve: no line names the host
        print("  Git command 'git -C /b/dd/package-cache/repositories/EmojiText-e315b3d9 config --get "
              "remote.origin.url' failed: fatal: cannot change to "
              "'/b/dd/package-cache/repositories/EmojiText-e315b3d9': No such file or directory")
    sys.exit(74)
if step == "fail":
    print("/b/Weather/ContentView.swift:12:5: error: cannot find type 'BindableObject' in scope")
    print("    @ObjectBinding var store")
    for i in range(40):
        print(f"note: line {{i}}")
    print("** BUILD FAILED **")
    sys.exit(65)
if step == "pods":  # Clendar's build with part of Pods/ committed
    print("/b/Pods/Pods.xcodeproj: error: Unable to open base configuration reference file "
          "'/b/Pods/Target Support Files/TPInAppReceipt/TPInAppReceipt.debug.xcconfig'.")
    print("** BUILD FAILED **")
    sys.exit(65)
if step == "include":  # the app's own .xcconfig includes a pods' one (Xcode 27.1's words)
    print("/b/Weather/App.xcconfig:1:1: error: could not find included file "
          "'../Pods/Target Support Files/Pods-Weather/Pods-Weather.debug.xcconfig' in search paths")
    print("** BUILD FAILED **")
    sys.exit(65)
if step == "apostrophe":  # Clendar's error under a folder with an apostrophe in its name
    print("/b/Bob's Apps/Pods/Pods.xcodeproj: error: Unable to open base configuration reference file "
          "'/b/Bob's Apps/Pods/Target Support Files/TPInAppReceipt/TPInAppReceipt.debug.xcconfig'.")
    print("** BUILD FAILED **")
    sys.exit(65)
if step == "manifest":  # CocoaPods' own Check Pods Manifest.lock phase
    print("error: The sandbox is not in sync with the Podfile.lock. Run 'pod install' or update your CocoaPods "
          "installation.")
    print("** BUILD FAILED **")
    sys.exit(65)
if step == "short":  # a failure with no error line: the agent's reply is the output's last lines
    print("note: the scheme has nothing to build")
    print("** BUILD FAILED **")
    sys.exit(65)
print("** BUILD SUCCEEDED **" if step in ("ok", "renamed", "writes", "needs-packages") else "done")
"""
XCODE_OWN = (".swiftpm/configuration/Package.resolved",
             "Weather.xcodeproj/xcuserdata/u.xcuserdatad/UserInterfaceState.xcuserstate",
             "Weather.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved")


@pytest.fixture
def ios(tmp_path, monkeypatch):
    """An iOS migration (Weather.xcodeproj, scheme Weather) and the stand-in xcodebuild as Xcode's."""
    if sys.platform == "win32":  # a #! script, and ios.build's .app copy: POSIX only, as xcodebuild is macOS's
        pytest.skip("the stand-in xcodebuild is a POSIX script")
    calls = tmp_path / "calls"
    calls.mkdir()
    program = tmp_path / "xcodebuild"
    stand_in(program, XCODEBUILD.replace("CALLS", repr(str(calls))).replace("XCODE_OWN", repr(XCODE_OWN))
             .replace("BOXED", repr(ios_build.BOXED_ONLY)))
    monkeypatch.setattr(ios_build, "XCODEBUILD", str(program))
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(tmp_path / "Xcode.app", "27.2", 27))
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: True)  # online, unless a test says not
    m = layout.Migration(tmp_path / "w" / "Weather")
    for d in (m.original / "Weather.xcodeproj", m.original / "Weather", m.records, m.logs, m.work):
        d.mkdir(parents=True)
    (m.original / "Weather/ContentView.swift").write_text("struct ContentView {}\n")
    layout.write_record(m, {"format": 1, "id": "abc", "app": "Weather", "app_id": APP_ID,
                            "module": "Weather.xcodeproj", "variant": "Weather", "source_platform": "ios",
                            "answers": {"build_fix": "refused"}})

    def plan(*steps):
        (calls / "plan").write_text(" ".join(steps))

    def calls_made():
        return [json.loads((calls / f"call-{i}.json").read_text()) for i in range(len(list(calls.glob("call-*"))))]

    return m, plan, calls_made


def test_xcodebuild_line_signs_to_run_locally(tmp_path):
    """The Simulator debug build is ad-hoc signed into harmonify's DerivedData, the Simulator its destination, no -sdk."""
    dd = tmp_path / "dd"
    argv, cwd = ios_build.command(tmp_path / "copy/Weather.xcworkspace", "Weather", dd)
    assert argv[1:] == ["build", "-workspace", str(tmp_path / "copy/Weather.xcworkspace"), "-scheme", "Weather",
                        "-destination", "generic/platform=iOS Simulator", "ARCHS=arm64", "-configuration", "Debug",
                        "-derivedDataPath", str(dd), "-clonedSourcePackagesDirPath", str(dd / "SourcePackages"),
                        "-packageCachePath", str(dd / "package-cache"),
                        "-skipMacroValidation", "-skipPackagePluginValidation", "CODE_SIGN_STYLE=Manual",
                        "CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM=", "PROVISIONING_PROFILE_SPECIFIER=",
                        *ios_build.NO_OWN_SANDBOX, *ios_build.OWN_FOLDERS] and cwd is None
    argv, cwd = ios_build.command(tmp_path / "copy/pkg/Package.swift", "Weather", dd)
    assert "-project" not in argv and "-workspace" not in argv and cwd == str(tmp_path / "copy/pkg")
    assert "-sdk" not in argv and argv[argv.index("-destination") + 1] == "generic/platform=iOS Simulator"


def test_command_for_iphone_builds_unsigned_for_device(tmp_path):
    """For an iPhone the original is built unsigned for any iPhone into the device's products folder, never -sdk."""
    dd = tmp_path / "dd"
    argv = ios_build.command(tmp_path / "copy/Weather.xcworkspace", "Weather", dd, ("Clocks",), kind="iphone")[0]
    assert argv[argv.index("-destination") + 1] == "generic/platform=iOS" and "-sdk" not in argv
    assert "CODE_SIGNING_ALLOWED=NO" in argv and not [a for a in argv if a.startswith(("CODE_SIGN_IDENTITY", "CODE_SIGN_STYLE"))]
    assert f"HARMONIFY_PRODUCTS_Clocks={dd / 'Build/Products/Debug-iphoneos'}" in argv


def test_a_migration_keeps_the_ios_device_it_started_with():
    """The kind is read from the migration's record; one made before iPhones were possible ran in the Simulator."""
    assert ios_build.ios_kind({"run": {"ios_device": "iphone"}}) == "iphone"
    assert ios_build.ios_kind({"run": {"android_device": "phone"}}) == "simulator"
    assert ios_build.ios_kind({}) == "simulator"


def test_the_xcode_build_box_reaches_only_the_originals_swift_package_hosts(tmp_path):
    """Every boxed xcodebuild reaches only the original's Swift package hosts, with its own home and no proxy variable."""
    original, copy = tmp_path / "original", tmp_path / "copy"
    (original / "App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm").mkdir(parents=True)
    (original / "App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved").write_text(json.dumps(
        {"pins": [{"identity": "a", "location": "https://github.com/a/a.git"},
                  {"identity": "b", "location": "https://git.corp.example:8443/b.git"},
                  {"identity": "c", "location": "git@github.com:c/c.git"}], "version": 2}), encoding="utf-8")
    (original / "App.xcodeproj/project.pbxproj").write_text(
        'XCRemoteSwiftPackageReference "x" */ = { isa = XCRemoteSwiftPackageReference; '
        'repositoryURL = "https://gitlab.com/x/x"; };', encoding="utf-8")
    (original / "Vendor").mkdir()  # a local package's binary target: Xcode downloads its zip
    (original / "Vendor/Package.swift").write_text(
        '.binaryTarget(name: "Z", url: "https://dl.example/z.xcframework.zip", checksum: "0")', encoding="utf-8")
    (copy / "Pkg").mkdir(parents=True)
    (copy / "Pkg/Package.swift").write_text('.package(url: "https://agent-added.example/p.git", from: "1.0.0")',
                                            encoding="utf-8")
    hosts = tuple(project.package_hosts(original))
    assert set(hosts) == {"github.com", "git.corp.example:8443", "gitlab.com", "dl.example"} and project.package_hosts(copy) == [
        "agent-added.example"]
    p = ios_build.box_policy(copy, tmp_path / "dd", tmp_path / "home", "/Applications/Xcode.app/Contents/Developer",
                             {"PATH": "/usr/bin", "HTTPS_PROXY": "http://u:p@proxy:8080"}, hosts, None)
    assert p.net == "fetch" and p.hosts == hosts and p.rw == (copy, tmp_path / "dd", tmp_path / "home")
    assert p.env == {"PATH": "/usr/bin", "HOME": str(tmp_path / "home"), "CFFIXED_USER_HOME": str(tmp_path / "home"),
                     "TMPDIR": str(tmp_path / "home/tmp")} and p.cwd == copy
    argv = ios_build.command(copy / "App.xcodeproj", "App", tmp_path / "dd")[0]
    assert set(ios_build.NO_OWN_SANDBOX) <= set(argv)  # no sandbox of Xcode's or Swift's inside the box: it can't start
    assert ios_build.box_policy(copy, tmp_path / "dd", tmp_path / "home", "/X", {}, (), None).net == "none"
    history = tmp_path / "data/git"  # the Git history build-copy/.git names, read only
    assert history in ios_build.box_policy(copy, tmp_path / "dd", tmp_path / "home", "/X", {}, (), None,
                                           ro=(history,)).ro


@pytest.mark.parametrize("data, outcome", [(b"archive", "built"), (b"corrupt", "source-only")])
def test_binary_artifacts_use_the_private_cache_without_opening_the_builds_network(ios, monkeypatch, data, outcome):
    m, _, _ = ios
    url = "https://github.com/sparkle-project/Sparkle/releases/download/2.9.5/Sparkle-for-Swift-Package-Manager.zip"
    output = f"failed downloading '{url}' which is required by binary target 'Sparkle': downloadError(\"DNS\")"
    requests = []

    class Response(io.BytesIO):
        status = 200
        headers = {"Content-Length": "7"}

    class Opener:
        def open(self, request, timeout):
            requests.append(request.full_url)
            return Response(data)

    monkeypatch.setattr(ios_build.network, "opener", lambda *a, **k: Opener())
    monkeypatch.setattr(ios_build.network, "proxy", lambda: None)
    (m.original / "Package.swift").write_text('.package(url: "https://github.com/a/a.git", from: "1.0.0")')
    (m.folder.parents[1] / "calls/settings").write_text("artifact:" + url)
    build._record(m, agent_wrote=True)  # a boxed build: one outside the box downloads for itself
    ios_build.step3(m, Run(), None)
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == outcome
    assert (m.records / build.ORIGINAL_APP).exists() == (outcome == "built")
    assert requests == [url]
    cache = ios_build.derived(m) / "package-cache"
    assert not ios_build.artifacts.fetch(m.data, cache, output.replace("github.com", "untrusted.example"),
                                         ("github.com",))
    assert requests == [url]


@pytest.mark.parametrize("url", ["http://github.com/a.zip", "https://untrusted.example/a.zip", "file:///secret"])
def test_binary_artifact_redirects_stay_on_the_allowed_https_hosts(url):
    import urllib.error
    import urllib.request

    redirects = ios_build.artifacts.Redirects(("github.com", "release-assets.githubusercontent.com"))
    with pytest.raises(urllib.error.HTTPError):
        redirects.redirect_request(urllib.request.Request("https://github.com/a.zip"), None, 302, "Found", {}, url)


def test_the_build_box_reads_xcodes_downloaded_toolchains_named_by_xcodes_own_variables(monkeypatch, tmp_path):
    """The build box is handed Xcode's downloaded toolchains through EXTERNAL_TOOLCHAINS_DIR and TOOLCHAINS, read-only."""
    found = {"/X": (("metal.1", "/private/var/run/mnt/a"), ("other.2", "/mnt/b"))}
    monkeypatch.setattr(xcode, "downloaded_toolchains", lambda developer: found.get(developer, ()))
    p = ios_build.box_policy(tmp_path / "copy", tmp_path / "dd", tmp_path / "home", "/X", {"PATH": "/usr/bin"}, (),
                             None)
    assert p.ro == (Path("/X"), Path("/private/var/run/mnt/a"), Path("/mnt/b"))
    assert p.env["EXTERNAL_TOOLCHAINS_DIR"] == "/private/var/run/mnt/a:/mnt/b"
    assert p.env["TOOLCHAINS"] == "metal.1 other.2 $(inherited)"
    p = ios_build.box_policy(tmp_path / "copy", tmp_path / "dd", tmp_path / "home", "/Y", {"PATH": "/usr/bin"}, (),
                             None)
    assert p.ro == (Path("/Y"),) and not {"EXTERNAL_TOOLCHAINS_DIR", "TOOLCHAINS"} & set(p.env)


def test_good_build_keeps_the_app_folder(ios, monkeypatch):
    """A good build saves the .app as records/original-app.app; once the agent may have written the copy, it is boxed."""
    m, plan, calls_made = ios
    started, popen = [], build.box.popen  # each box as it starts (the settings read, the build), build-copy/.git then
    monkeypatch.setattr(build.box, "popen", lambda policy, argv, **k: started.append(
        (policy, os.path.isfile(m.build_copy / ".git"))) or popen(policy, argv, **k))
    assert build.pending(m, layout.open(m.folder)[1])
    assert ios_build.step3(m, Run(), None) is None
    record = layout.open(m.folder)[1]
    assert (record["android_build"]["outcome"], record["android_build"]["variant"]) == ("built", "Weather")
    assert record["source_apk_built"] is True and not build.pending(m, record)
    app = m.records / build.ORIGINAL_APP
    assert plistlib.loads((app / "Info.plist").read_bytes())["CFBundleIdentifier"] == APP_ID
    [call] = calls_made()
    assert call["argv"][call["argv"].index("-derivedDataPath") + 1] == str(m.data / "android-build/DerivedData")
    assert call["argv"][call["argv"].index("-project") + 1] == str(m.build_copy / "Weather.xcodeproj")
    assert call["developer"] == str(Path(m.folder).parents[1] / "Xcode.app/Contents/Developer")
    assert not (m.data / "android-build").exists() and not list(m.build_copy.glob("**/DerivedData"))
    assert not started and not set(ios_build.NO_OWN_SANDBOX) & set(call["argv"])
    build._record(m, agent_wrote=True)
    assert ios_build.run(build._Step(m, None, None, Run(), record), "Weather.xcodeproj", "Weather").ok
    assert len(started) == 2 and all(m.history in p.ro and m.history not in p.rw for p, _ in started)  # settings, build
    assert set(ios_build.NO_OWN_SANDBOX) <= set(calls_made()[-1]["argv"])


def test_a_boxed_builds_swift_packages_come_from_the_original_resolved_outside_the_box(ios, monkeypatch, tmp_path):
    """A boxed build gets the original's Swift packages resolved outside the box, never build-copy/'s or via a link."""
    m, plan, _ = ios
    resolved = "Weather.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
    (m.original / resolved).parent.mkdir(parents=True)
    (m.original / resolved).write_text(json.dumps({"pins": [
        {"identity": "sparkle", "location": "https://github.com/sparkle-project/Sparkle"}], "version": 2}))
    stand_in(tmp_path / "resolver", f"""#!{sys.executable}
import json, sys
from pathlib import Path
pins = json.loads(Path(sys.argv[sys.argv.index("-project") + 1], {resolved.split("/", 1)[1]!r}).read_text())["pins"]
for pin in pins:  # each package its project pins, downloaded
    Path(sys.argv[sys.argv.index("-clonedSourcePackagesDirPath") + 1], "artifacts", pin["identity"]).mkdir(parents=True)
""")
    monkeypatch.setattr(project, "XCODEBUILD", str(tmp_path / "resolver"))
    scaffold.build_copy(m)
    packages = m.data / "android-build/DerivedData/SourcePackages"
    step = ios_build._Step(m, None, None, Run(), {})
    assert ios_build.run(step, "Weather.xcodeproj", "Weather").ok and not packages.exists()  # its own build's to fetch
    build._record(m, agent_wrote=True)
    (m.build_copy / resolved).write_text(json.dumps({"pins": [  # the agent's copy pins its own package instead
        {"identity": "agents-own", "location": "https://github.com/agent/own"}], "version": 2}))
    plan("needs-packages")
    assert ios_build.run(step, "Weather.xcodeproj", "Weather").ok
    assert os.listdir(packages / "artifacts") == ["sparkle"]
    outside = tmp_path / "outside"  # a folder outside the box, linked where the packages go
    outside.mkdir()
    files.remove_tree(m.data, "android-build/DerivedData/SourcePackages")
    packages.symlink_to(outside)
    plan("needs-packages")
    assert not ios_build.run(step, "Weather.xcodeproj", "Weather").ok and list(outside.iterdir()) == []


def test_an_app_the_project_builds_into_its_own_folder_is_built_into_harmonifys(ios):
    """An app its project builds elsewhere is built into harmonify's DerivedData; extensions and pods never move."""
    m, plan, calls_made = ios
    own = m.build_copy / "Products/Debug-iphonesimulator"
    calls = m.folder.parents[1] / "calls"  # the stand-in's folder (the ios fixture's)
    (calls / "own").write_text(str(own))
    app, ext, lib = "com.apple.product-type.application", "com.apple.product-type.app-extension", "x.static-library"
    rows = [("Weather", app, own, "Weather"),
            ("Wetter", app, "DD/Build/Products/Debug-iphonesimulator/Wetter", "ÜTF_8"),
            ("Clock", app, "DD/Build/Products/Debug", "Clocks"),
            ("Home", app, "DD/Build/Products/Debug-iphonesimulator", "Home"),  # where harmonify looks: stays
            ("Share", ext, own, "Extensions"),
            ("Pods-Kit", lib, "DD/Build/Products/Debug-iphonesimulator/Pods-Kit", "Pods")]
    (calls / "settings").write_text(
        "Build settings from command line:\n    HARMONIFY_PROJECT = $(PROJECT_NAME:c99extidentifier)\n\n" + "".join(
            f"Build settings for action build and target {name}:\n    CONFIGURATION_BUILD_DIR = {folder}\n"
            f"    HARMONIFY_PROJECT = {project_key}\n    PRODUCT_TYPE = {kind}\n\n"
            for name, kind, folder, project_key in rows), encoding="utf-8")
    ios_build.step3(m, Run(), None)
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "built"
    [call] = calls_made()
    dd = m.data / "android-build/DerivedData"
    assert {a for a in call["argv"] if a.startswith("HARMONIFY_PRODUCTS_")} == {
        f"HARMONIFY_PRODUCTS_{p}={dd / ios_build.PRODUCTS}" for p in ("Weather", "ÜTF_8", "Clocks")}
    assert not own.exists()
    step, stale = ios_build._Step(m, None, None, Run(), {}), m.build_copy / build.AGENT_OUTPUT
    assert ios_build.run(step, "Weather.xcodeproj", "Weather", agent_out=True).ok
    assert "Build settings" not in stale.read_text() and len(calls_made()) == 2  # the agent reads the build's output
    stale.write_text("cannot find type 'BindableObject' in scope\n")  # the agent's earlier build
    (calls / "settings").write_text("xcodebuild: error: Could not resolve package dependencies:\n  offline\n")
    r = ios_build.run(step, "Weather.xcodeproj", "Weather", agent_out=True)
    assert not r.ok and len(calls_made()) == 2
    for said in (r.agent, stale.read_text(), r.log.read_text()):
        assert "Could not resolve package dependencies" in said and "BindableObject" not in said


@pytest.mark.parametrize("step", ["fail", "silent"])
def test_an_app_left_by_a_failed_build_is_never_the_original(ios, step):
    """Only rc 0 with BUILD SUCCEEDED is built, and the record keeps the compiler's error line."""
    m, plan, _ = ios
    plan(step)
    ios_build.step3(m, Run(), None)
    ab = layout.open(m.folder)[1]["android_build"]
    assert (ab["outcome"], ab["why"]) == ("source-only", "failed")  # no relay: no build-fix agent
    assert not (m.records / build.ORIGINAL_APP).exists()
    if step == "fail":
        assert "cannot find type 'BindableObject'" in ab["error"]


@pytest.mark.parametrize("down, said, wrote", [("network", "blocked", False), ("github.com", "blocked", False),
                                               ("github.com", "nodns", False), ("github.com", "blocked", True),
                                               ("github.com", "fail", False)])
def test_a_failed_build_offline_waits_and_one_with_its_package_host_down_falls_back(ios, monkeypatch, down, said, wrote):
    """A failed build waits while the network is down; with only a package host down it falls back naming that host."""
    m, plan, calls_made = ios
    if said != "blocked":  # there the host comes from Xcode's own line
        (m.original / "Weather.xcodeproj/project.pbxproj").write_text(
            'repositoryURL = "https://github.com/Dimillian/EmojiText";\n')
    layout.write_record(m, {**layout.open(m.folder)[1], "answers": {"build_fix": "allowed"},
                            "android_build": {"agent_wrote": wrote}})
    plan(said, "ok")
    online = [False]
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: online[0] or (down != "network" and down not in url))
    monkeypatch.setattr(project, "resolve", lambda *a, **k: "")
    waits, rounds = [], []
    monkeypatch.setattr(build, "_wait", lambda s: (waits.append(1), online.__setitem__(0, True)))
    monkeypatch.setattr(build, "_fix", lambda *a, **k: (rounds.append(1), SimpleNamespace(apk=None, why="no_progress",
                                                                                         text=None, stop=None))[1])
    ios_build.step3(m, Run(), None, relay=object())
    ab = layout.open(m.folder)[1]["android_build"]
    if down == "network":
        assert waits == [1] and not rounds and len(calls_made()) == 2 and ab["outcome"] == "built"
    elif wrote or said == "fail":
        assert not waits and rounds == [1] and (ab["outcome"], ab["why"]) == ("source-only", "no_progress")
    else:
        assert not waits and not rounds and len(calls_made()) == 1
        assert (ab["outcome"], ab["why"], ab["host"]) == ("source-only", "unreachable", "github.com")


class Svc:
    """The build-fix agent's BuildService as its build sees it."""

    def halt(self, stop, text):
        self.stop = stop
        return False, text


def _agent_step(m):
    s = build._Step(m, None, None, Run(), layout.open(m.folder)[1])
    s.fixer = type("F", (), {"skip": frozenset()})()
    from harmonify.migration import scaffold
    scaffold.build_copy(m)
    return s


def test_the_agents_build_keeps_its_app_for_the_round(ios):
    """`harmonify-build build` keeps a good .app as ok.app with the snapshot, and a failed one replies its error."""
    m, plan, _ = ios
    s = _agent_step(m)
    plan("fail", "ok")
    ok, text = ios_build._agent_build(s, "Weather.xcodeproj", "Weather", Svc())
    assert not ok and text.startswith("BUILD FAILED\n") and "cannot find type 'BindableObject'" in text
    assert "BUILD FAILED" in (m.build_copy / build_fix.OUTPUT).read_text()
    assert build_fix.good_apk(m, build_fix.snapshot(m.build_copy, frozenset())) is None
    ok, text = ios_build._agent_build(s, "Weather.xcodeproj", "Weather", Svc())
    assert ok and text.startswith("BUILD OK")
    app = build_fix.good_apk(m, build_fix.snapshot(m.build_copy, frozenset()))
    assert app == m.data / "android-build/ok.app" and (app / "Info.plist").is_file()


def test_the_agent_reads_a_boxed_xcodebuild_as_it_reads_an_unboxed_one(ios):
    """The agent reads a boxed xcodebuild as an unboxed one: only the box's two exact extra lines are left out."""
    m, plan, _ = ios
    s = _agent_step(m)
    got = {}
    for step in ("short", "boxed-short", "ok", "boxed-ok"):
        plan(step)
        ok, text = ios_build._agent_build(s, "Weather.xcodeproj", "Weather", Svc())
        got[step] = ok, text, (m.build_copy / build_fix.OUTPUT).read_text()
    logs = sorted(m.logs.glob("ios-build-*.log"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    assert [sum(line in log.read_text() for line in ios_build.BOXED_ONLY) for log in logs] == [0, 2, 0, 2]
    assert not got["short"][0] and "nothing to build" in got["short"][1] and got["ok"][0]
    if sys.platform == "darwin":
        assert got["boxed-short"] == got["short"] and got["boxed-ok"] == got["ok"]
    else:
        assert all(line in got["boxed-short"][1] and line in got["boxed-ok"][2] for line in ios_build.BOXED_ONLY)
    head = "2026-11-10 05:29:23.454 xcodebuild[74918:11453176] "
    assert all(ios_build.boxed_only(head + line) for line in ios_build.BOXED_ONLY)
    assert not any(ios_build.boxed_only(line) for line in (*ios_build.BOXED_ONLY, head + ios_build.BOXED_ONLY[0] + " ",
                   head.replace("xcodebuild", "actool") + ios_build.BOXED_ONLY[0], "x" + head + ios_build.BOXED_ONLY[1]))


@pytest.mark.parametrize(("major", "kind"), [(26, "simulator"), (27, "simulator"), (27, "iphone")])
def test_ios_build_failure_starts_build_fix_with_ios_goal(ios, monkeypatch, tmp_path, major, kind):
    """A failed build goes to the build-fix agent with the iOS goal; before Xcode 27 it falls back with no agent."""
    m, plan, _ = ios
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(tmp_path / "Xcode.app", f"{major}.1", major))
    layout.write_record(m, layout.open(m.folder)[1] | {"answers": {"build_fix": "allowed"}, "run": {"ios_device": kind}})
    made = []

    class Fixer:
        def __init__(self, m, run, state, backend, relay, agent, **kw):
            made.append(kw)

        def open(self):
            pass

        def round(self):
            app = m.data / "android-build/ok.app"
            app.mkdir(parents=True)
            (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": APP_ID}))
            return build_fix.Outcome(apk=app)

        def close(self):
            pass

    monkeypatch.setattr(build_fix, "Fixer", Fixer)
    plan("fail")
    assert ios_build.step3(m, Run(), None, None, relay=object()) is None
    built = layout.open(m.folder)[1]["android_build"]
    if major < 27:
        assert made == [] and (built["outcome"], built["why"], built["text"]) == ("source-only", "xcode_old", "26.1")
        return
    assert made == [{"goal": "agent/build-goal-ios.md", "word": "ios_build"}
                    | ({"note": "agent/build-goal-iphone.md"} if kind == "iphone" else {})]
    assert built["outcome"] == "built"
    assert (m.records / build.ORIGINAL_APP / "Info.plist").is_file()


def test_fixer_writes_the_goal_it_is_given(ios, monkeypatch):
    m, _, _ = ios
    from harmonify.migration import agent_loop, scaffold
    scaffold.build_copy(m)
    relay = type("R", (), {"port": lambda self: 1})()
    monkeypatch.setattr(agent_loop, "write_values", lambda *a: None)
    f = build_fix.Fixer(m, None, None, None, relay, lambda svc: (False, ""), goal=ios_build.GOAL)
    f._files()
    simulator = (agent_loop.PKG / "agent/build-goal-ios.md").read_bytes()
    assert (m.build_copy / build_fix.GOAL).read_bytes() == simulator
    # an iPhone build: the Simulator's goal whole, then the iPhone's part
    f = build_fix.Fixer(m, None, None, None, relay, lambda svc: (False, ""), goal=ios_build.GOAL,
                        note=ios_build.IPHONE_NOTE)
    f._files()
    assert (m.build_copy / build_fix.GOAL).read_bytes() == simulator + (agent_loop.PKG / ios_build.IPHONE_NOTE).read_bytes()


# Clendar's Manifest.lock, cut down: subspecs, a pod whose name begins with another's and the pods it pulls in
CLENDAR_PODS = """PODS:
  - ASN1Swift (1.2.3)
  - R.swift (6.1.0):
    - R.swift.Library (~> 5.3.0)
  - R.swift.Library (5.3.0)
  - SwiftFormat/CLI (0.47.4)
  - TPInAppReceipt (3.3.2):
    - TPInAppReceipt/Core (= 3.3.2)
  - TPInAppReceipt/Core (3.3.2):
    - ASN1Swift (~> 1.2.3)

DEPENDENCIES:
  - R.swift
  - SwiftFormat/CLI
  - TPInAppReceipt

COCOAPODS: 1.17.0
"""
ALL_PODS = ("ASN1Swift", "R.swift", "R.swift.Library", "SwiftFormat", "TPInAppReceipt", "Pods-Weather")
PODS_PHASE = '/* [CP] Check Pods Manifest.lock */ = {isa = PBXShellScriptBuildPhase; name = "[CP] Check Pods Manifest.lock";'


OLD_PODS = CLENDAR_PODS.replace("1.17.0", "1.5.3")
NO_VERSION = CLENDAR_PODS.replace("COCOAPODS: 1.17.0\n", "")


@pytest.mark.parametrize("lock, manifest, folders, failed, installed", [
    (None, None, None, "pods", False),  # no Pods/ at all
    (CLENDAR_PODS, CLENDAR_PODS, ("R.swift", "R.swift.Library", "SwiftFormat", "Pods-Weather"), "pods", False),
    (CLENDAR_PODS, CLENDAR_PODS, ("ASN1Swift", *ALL_PODS[2:]), "pods", False),  # R.swift's missing, R.swift.Library's
    (CLENDAR_PODS, CLENDAR_PODS.replace("  - ASN1Swift (1.2.3)\n", ""), ALL_PODS, "manifest", False),  # older Pods/
    (CLENDAR_PODS, "", ALL_PODS, "manifest", False),  # no Manifest.lock
    (CLENDAR_PODS, CLENDAR_PODS, ALL_PODS, "pods", True),
    (CLENDAR_PODS, CLENDAR_PODS, ("ASN1Swift-iOS", "ASN1Swift-macOS", *ALL_PODS[1:]), "pods", True),  # two platforms
    # CocoaPods before 1.6 makes no folder for a binary-only pod (its 1.5.3 installer returns first): the locks decide
    (OLD_PODS, OLD_PODS, ALL_PODS[1:], "pods", True),
    (NO_VERSION, NO_VERSION, ALL_PODS[1:], "pods", True),  # no generator version: the locks decide
], ids=["no-pods", "clendar", "prefix", "stale", "no-manifest", "installed", "two-platforms", "cocoapods-1.5",
        "no-version"])
def test_pods_not_installed_fall_back_without_the_ai(ios, monkeypatch, lock, manifest, folders, failed, installed):
    """Pods `pod install` didn't install fall back to the source code without the AI; installed pods get a round."""
    m, plan, _ = ios
    (m.original / "Podfile").write_text("pod 'TPInAppReceipt'\n")
    (m.original / "Weather.xcodeproj/project.pbxproj").write_text(PODS_PHASE)
    if lock is not None:
        (m.original / "Podfile.lock").write_text(lock)
        (m.original / "Pods/Target Support Files").mkdir(parents=True)
        if manifest:
            (m.original / "Pods/Manifest.lock").write_text(manifest)
        for name in folders:
            (m.original / "Pods/Target Support Files" / name).mkdir()
    layout.write_record(m, layout.open(m.folder)[1] | {"answers": {"build_fix": "allowed"}})
    monkeypatch.setattr(build_fix, "Fixer", Rounds)
    plan(failed, "ok")
    said = []
    state = type("State", (), {"steps": {}, "add_build": lambda self: None, "begin": lambda self, k: None,
                               "activity": type("A", (), {"set": lambda self, w: None})(),
                               "say": lambda self, line: said.append(line), "drop_build": lambda self: None,
                               "built": ""})()
    ios_build.step3(m, Run(), state, None, relay=object())
    outcome = layout.open(m.folder)[1]["android_build"]["outcome"]
    assert (outcome, said.count(t("ios_build.no_pods"))) == (("built", 0) if installed else ("source-only", 1))


class Rounds:
    """A build-fix agent whose rounds change nothing (no app, no ending): harmonify builds again after each."""

    def __init__(self, *a, **k):
        pass

    def open(self):
        pass

    def round(self):
        return build_fix.Outcome()

    def close(self):
        pass


class PodRounds(Rounds):
    """A repair that updates Podfile.lock in its first round and catches Pods/Manifest.lock up in its second."""

    def __init__(self, m, *a, **k):
        self.m, self.n = m, 0

    def open(self):
        build._record(self.m, agent_wrote=True)  # as the real Fixer does before its first round

    def round(self):
        self.n += 1
        lock = self.m.build_copy / "Podfile.lock"
        if self.n == 1:
            lock.write_text(CLENDAR_PODS.replace("R.swift (6.1.0)", "R.swift (6.2.0)"))
        else:
            (self.m.build_copy / "Pods/Manifest.lock").write_text(lock.read_text())
        return build_fix.Outcome()


def _pods_of(m, phase=PODS_PHASE, manifest=CLENDAR_PODS, folders=ALL_PODS, module="Weather.xcodeproj"):
    (m.original / "Podfile").write_text("pod 'TPInAppReceipt'\n")
    (m.original / "Weather.xcodeproj/project.pbxproj").write_text(phase)
    if module == "Weather.xcworkspace":  # the workspace `pod install` made, as Clendar's
        (m.original / module).mkdir()
        (m.original / module / "contents.xcworkspacedata").write_text(
            '<Workspace version = "1.0"><FileRef location = "group:Weather.xcodeproj"></FileRef>'
            '<FileRef location = "group:Pods/Pods.xcodeproj"></FileRef></Workspace>')
    (m.original / "Podfile.lock").write_text(CLENDAR_PODS)
    (m.original / "Pods/Target Support Files").mkdir(parents=True)
    if manifest:
        (m.original / "Pods/Manifest.lock").write_text(manifest)
    for name in folders:
        (m.original / "Pods/Target Support Files" / name).mkdir()
    layout.write_record(m, layout.open(m.folder)[1] | {"module": module, "answers": {"build_fix": "allowed"}})


def test_another_apps_pods_never_stop_the_selected_apps_repair(ios, monkeypatch):
    """Another app's uninstalled pods beside the selected project never stop its build-fix round."""
    m, plan, _ = ios
    _pods_of(m, phase="/* no CocoaPods here */", manifest="")
    monkeypatch.setattr(build_fix, "Fixer", Rounds)
    plan("fail", "ok")
    ios_build.step3(m, Run(), None, None, relay=object())
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "built"


@pytest.mark.parametrize("module", ["Weather.xcodeproj", "Weather.xcworkspace"])
@pytest.mark.parametrize("failed, outcome", [("pods", "source-only"), ("include", "source-only"),
                                             ("apostrophe", "source-only"), ("fail", "built")])
def test_only_a_build_that_failed_on_its_pods_stops_before_the_ai(ios, monkeypatch, module, failed, outcome):
    """Only a build that failed on a pod's settings file stops before the AI; one failing on its own code gets a round."""
    m, plan, _ = ios
    _pods_of(m, folders=("R.swift", "R.swift.Library", "SwiftFormat", "Pods-Weather"), module=module)
    monkeypatch.setattr(build_fix, "Fixer", Rounds)
    plan(failed, "ok")
    ios_build.step3(m, Run(), None, None, relay=object())
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == outcome


def test_a_repair_that_changes_the_pods_goes_on_to_its_next_round(ios, monkeypatch):
    """Once the agent may have written the copy, a Podfile.lock out of step is its repair in progress: its round comes."""
    m, plan, _ = ios
    _pods_of(m)
    monkeypatch.setattr(build_fix, "Fixer", PodRounds)
    plan("fail", "manifest", "ok")
    ios_build.step3(m, Run(), None, None, relay=object())
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "built"


def test_a_stale_app_is_never_the_original(ios, monkeypatch):
    """Only what this build made is the original, never an earlier build's .app left in DerivedData."""
    m, plan, _ = ios
    layout.write_record(m, layout.open(m.folder)[1] | {"answers": {"build_fix": "allowed"}})
    monkeypatch.setattr(build_fix, "Fixer", Rounds)
    plan("fail", "renamed")
    ios_build.step3(m, Run(), None, None, relay=object())
    assert layout.open(m.folder)[1]["android_build"]["outcome"] == "built"
    assert (m.records / build.ORIGINAL_APP / "WeatherApp").is_file()


def test_xcodes_own_writes_are_never_the_ais(ios):
    """Xcode's own writes into the project are never the AI's change, so the changes list stays empty."""
    m, plan, _ = ios
    s = _agent_step(m)
    plan("writes")
    before = build_fix.snapshot(m.build_copy, frozenset())
    ok, _ = ios_build._agent_build(s, "Weather.xcodeproj", "Weather", Svc())
    assert ok and all((m.build_copy / rel).is_file() for rel in XCODE_OWN)
    assert build_fix.snapshot(m.build_copy, frozenset()) == before
    assert build_fix.good_apk(m, before) == m.data / "android-build/ok.app"
    assert build_fix.write_changes(m) == [] and "xcode" not in (m.records / build_fix.CHANGES).read_text()


@pytest.mark.parametrize("history", [False, True])
def test_a_swift_playgrounds_apps_build_copy_keeps_its_swiftpm_name(tmp_path, history):
    """A Swift Playgrounds app's build copy keeps its .swiftpm folder name, even after the original is renamed."""
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(proj), *args], check=True,
                       capture_output=True)

    tools_config(tmp_path)
    proj = tmp_path / "Spring.swiftpm"
    (proj / "Sources").mkdir(parents=True)
    (proj / "Package.swift").write_text('let package = Package(name: "Spring", products: [.iOSApplication(name: "S")])')
    (proj / "Sources/App.swift").write_text("v1\n")
    (proj / ".env").write_text("API_TOKEN=decoy-value-1234567890\n")
    (proj / "credentials.json").write_text('{"client_secret": "decoy-value-1234567890"}\n')
    if history:
        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "one")
    variant = Variant("Package.swift", "Spring", "dev.x.spring", "", title="S")
    m, record = scaffold.create(Project(proj, (variant,), "S"), variant, None, "com.x", run={}, platform="ios")
    assert record["format"] == json.loads(m.record_file.read_text())["format"] == layout.OWN_NAME_FORMAT == 3
    with pytest.MonkeyPatch.context() as older:  # a version before this one refuses it: it would build elsewhere
        older.setattr(layout, "FORMAT", layout.OPEN_FORMAT)
        with pytest.raises(config.ConfigError) as e:
            layout.open(m.folder)
        assert e.value.key == "layout.newer"
    copy = scaffold.build_copy(m)
    assert copy.name == "Spring.swiftpm" and (copy / "Package.swift").is_file()
    (copy / "Sources/App.swift").write_text("v2\n")
    proj = proj.rename(tmp_path / "Moved.swiftpm")
    layout.write_record(m, record | {"project": str(proj)})
    assert scaffold.build_copy(m) == m.build_copy == copy and (copy / "Sources/App.swift").read_text() == "v2\n"
    assert {".env", "credentials.json"} <= {h for h in build_fix.hidden(m) if (copy / h).is_file()}
    assert build_fix.write_changes(m) == [["Sources/App.swift", 1, 1]]
    assert "decoy" not in (m.records / build_fix.CHANGES).read_text()


@pytest.mark.symlinks
def test_a_link_on_the_projects_path_is_never_built(ios, tmp_path):
    """A link where the Xcode project was is refused as a failed build, and xcodebuild never runs."""
    m, plan, calls_made = ios
    s = _agent_step(m)
    outside = tmp_path / "outside.xcodeproj"
    outside.mkdir()
    (m.build_copy / "Weather.xcodeproj").rmdir()
    (m.build_copy / "Weather.xcodeproj").symlink_to(outside)
    ok, text = ios_build._agent_build(s, "Weather.xcodeproj", "Weather", Svc())
    assert not ok and text.startswith("BUILD FAILED") and "Weather.xcodeproj" in text and "link" in text
    assert calls_made() == []


@pytest.mark.parametrize("down", ["network", "github.com"])
def test_the_agents_build_halts_the_round_only_when_the_network_is_down(ios, monkeypatch, down):
    """The agent's build halts its round only when the network is down; one host down stays the agent's failure."""
    m, plan, _ = ios
    s = _agent_step(m)
    plan("blocked")
    monkeypatch.setattr(build.network, "reachable", lambda url, *a, **k: down != "network" and down not in url)
    svc = Svc()
    ok, text = ios_build._agent_build(s, "Weather.xcodeproj", "Weather", svc)
    if down == "network":
        assert (ok, text) == (False, build.NETWORK_STOP) and not svc.stop.ok
    else:
        assert not ok and text.startswith("BUILD FAILED\n") and not hasattr(svc, "stop")


def test_a_replaced_copy_halts_the_agents_build(ios, monkeypatch):
    """build-copy/ replaced during the agent's build halts the round, and step 3 falls back."""
    from harmonify.system import files
    m, _, _ = ios
    s = _agent_step(m)

    def replaced(*a):
        raise files.Replaced("build-copy")

    monkeypatch.setattr(build_fix, "snapshot", replaced)
    svc = Svc()
    assert ios_build._agent_build(s, "Weather.xcodeproj", "Weather", svc) == (False, build.REPLACED_STOP)
    assert isinstance(svc.stop, files.Replaced)


def test_the_run_builds_an_ios_record_with_xcode(tmp_path, monkeypatch):
    """The run's step 3 for an iOS record is ios.build's, then the Simulator unless step 3 kept no .app."""
    from harmonify.cli import start as start_questions  # noqa: F401  (the stand-ins' module imports it)
    from harmonify.messages import t
    from harmonify.migration import agent_loop
    from harmonify.migration.phones import Phones
    from test_finish import StandInRelay, StandInRun
    from test_index import make

    m = make("Weather_20261104-120000")
    m.original.mkdir(parents=True)
    layout.write_record(m, layout.open(m.folder)[1] | {"source_platform": "ios"})
    from test_records import NoList

    class Relay(StandInRelay):
        stopping = None

    for attr, value in (("Run", StandInRun), ("Relay", Relay), ("Inventory", NoList)):
        monkeypatch.setattr(agent_loop, attr, value)
    monkeypatch.setattr(agent_loop, "start_servers", lambda *a: None)
    # never this computer's phones (hm_lock("") lists them), as test_records' run
    monkeypatch.setattr(agent_loop, "hm_serial", lambda *a: "x")
    monkeypatch.setattr(agent_loop, "hm_lock", lambda *a: "x")
    monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: None)
    monkeypatch.setattr(build, "step3", lambda *a, **k: pytest.fail("Gradle's step 3"))
    built = []
    from harmonify import config
    from harmonify.ios import device

    def no_app(run, m, state):  # after the build: the Simulator's start (test_ios_run), never the Android install
        raise config.ConfigError("step 3 kept no iOS app to run")

    def kept(m, *a):
        built.append(m)
        (m.records / build.ORIGINAL_APP).mkdir()

    monkeypatch.setattr(ios_build, "step3", kept)
    monkeypatch.setattr(device, "start", no_app)
    monkeypatch.setenv("HARMONIFY_SERIAL", "hm1")  # never this computer's hdc
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", ""))
    assert built == [m] and out == ("error", t("migrate.ios_simulator_failed", why="step 3 kept no iOS app to run"))
    # a build that fell back to the source code only (no CocoaPods, the fix refused): the rounds run without the
    # Simulator, comparing with the source code
    (m.records / build.ORIGINAL_APP).rmdir()
    monkeypatch.setattr(ios_build, "step3", lambda m, *a: built.append(m))
    monkeypatch.setattr(device, "start", lambda *a: pytest.fail("the Simulator of a source-only migration"))
    rounds = []
    monkeypatch.setattr(agent_loop, "_until_finished", lambda run, m, model, agent, serial, current, state, phones,
                        *a: rounds.append((state.source, phones.ios)) or ("done", ""))
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", ""))
    assert out == ("done", "") and rounds == [("", None)]



def test_the_logs_name_the_ios_build(ios, monkeypatch, caplog):
    """harmonify's log says what it built: Xcode's iOS build of the scheme, never an Android build."""
    import logging
    m, plan, _ = ios
    caplog.set_level(logging.INFO, logger="harmonify")
    plan("fail")
    ios_build.step3(m, Run(), None)
    assert "iOS build with Xcode: scheme Weather" in caplog.text and "the iOS app wasn't built" in caplog.text
    monkeypatch.setattr(build.disk, "low", lambda *a, **k: [(m.folder, 0)])
    assert ios_build.step3(m, Run(), None) == ("disk-full", "")
    assert "the continue resumes the iOS build" in caplog.text and "Android" not in caplog.text


def _app(folder):
    """A built .app as xcodebuild leaves it: an executable, a framework's link, a read-only folder."""
    app = folder / "Weather.app"
    (app / "Frameworks/A.framework/Versions/A").mkdir(parents=True)
    (app / "Weather").write_text("binary")
    (app / "Weather").chmod(0o755)
    (app / "Frameworks/A.framework/Current").symlink_to("Versions/A")
    (app / "Frameworks/A.framework/Versions/A").chmod(0o555)
    return app


def test_the_app_is_copied_beneath_harmonify_data_never_through_a_link(ios, tmp_path):
    """records/original-app.app is copied through harmonify-data/, never through a link, keeping its modes and links."""
    m, _, _ = ios
    app = _app(tmp_path / "built")
    ios_build._copy(app, m.data, f"records/{build.ORIGINAL_APP}")
    copy = m.records / build.ORIGINAL_APP
    assert (copy / "Weather").read_text() == "binary" and (copy / "Weather").stat().st_mode & 0o777 == 0o755
    assert (copy / "Frameworks/A.framework/Current").readlink() == Path("Versions/A")
    assert (copy / "Frameworks/A.framework/Versions/A").stat().st_mode & 0o777 == 0o555
    assert [p.name for p in m.records.iterdir() if ".tmp-" in p.name] == []
    (copy / "Frameworks/A.framework/Versions/A").chmod(0o755)  # pytest's tmp_path cleanup
    outside = tmp_path / "outside"
    outside.mkdir()
    for p in m.records.iterdir():
        p.rename(tmp_path / p.name)
    m.records.rmdir()
    m.records.symlink_to(outside)
    with pytest.raises(OSError):
        ios_build._copy(app, m.data, f"records/{build.ORIGINAL_APP}")
    assert list(outside.iterdir()) == []
    (app / "Frameworks/A.framework/Versions/A").chmod(0o755)


def test_a_killed_copys_temp_folder_goes_at_the_next_build(ios, tmp_path):
    """A copy killed midway leaves a temp folder the next build deletes, never following a link of that name."""
    m, _, _ = ios
    (m.records / f"{build.ORIGINAL_APP}.tmp-dead/Frameworks").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("mine")
    (m.records / f"{build.ORIGINAL_APP}.tmp-link").symlink_to(outside)
    assert ios_build.step3(m, Run(), None) is None
    assert sorted(p.name for p in m.records.iterdir() if p.name.startswith(build.ORIGINAL_APP)) == [
        build.ORIGINAL_APP]
    assert (outside / "keep").read_text() == "mine"


def _saying(said):
    return type("State", (), {"steps": {}, "add_build": lambda self: None, "begin": lambda self, k: None,
                              "activity": type("A", (), {"set": lambda self, w: None})(),
                              "say": lambda self, line: said.append(line), "drop_build": lambda self: None,
                              "built": ""})()


def test_the_fallback_notice_names_the_ios_app(ios, monkeypatch, tmp_path):
    """The source-only notice names the iOS app and Xcode; a fix that couldn't start keeps its own reason."""
    m, plan, _ = ios
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(tmp_path / "Xcode.app", "26.3", 26))
    plan("fail")
    said = []
    ios_build.step3(m, Run(), _saying(said))
    assert said == ["The iOS app wasn't built: the iOS build failed (the report shows Xcode's error). harmonify "
                    "compares with the source code only."]
    said.clear()
    plan("fail")
    ios_build.step3(m, Run(), _saying(said), relay=object())  # the build-fix agent refused at the start
    assert said == ["The iOS app wasn't built: the AI isn't allowed to fix the iOS build (the fix_original_build "
                    "setting, or an answer at the migration's start). harmonify compares with the source code only."]
    record = {k: v for k, v in layout.open(m.folder)[1].items() if k != "source_platform"}
    said.clear()
    build._fallback(build._Step(m, _saying(said), None, Run(), record), "failed")
    assert said == ["The Android app wasn't built: the Android build failed (the report shows Gradle's error). "
                    "harmonify compares with the source code only."]


@pytest.mark.parametrize("platform,want", [
    ("ios", "iOS app built after the AI changed 2 files (the report lists them)"),
    (None, "Android app built after the AI changed 2 files (the report lists them)")])
def test_an_ai_fixed_build_names_its_platform(tmp_path, monkeypatch, platform, want):
    """The notice after a build the AI fixed names the app the customer gave: never "Android app" for an iOS one."""
    from harmonify.android import build as android_build
    from harmonify.migration import build_fix, layout
    from test_records import mig
    m = mig(tmp_path / "m")
    record = {"format": layout.FORMAT, "android_build": {"outcome": "built", "agent_wrote": True}}
    if platform:
        record["source_platform"] = platform
    layout.write_record(m, record)
    monkeypatch.setattr(build_fix, "write_changes", lambda m: ["App/A.swift", "App/B.swift"])
    said = []
    state = type("State", (), {"say": lambda self, text: said.append(text)})()
    android_build._changes(type("Step", (), {"m": m, "state": state})())
    assert said == [want]


def _tuist_project(m, tmp_path, where, folder="."):
    """Weather as a Tuist project in `folder` of the app, and a stand-in tuist at `where` that logs each call (when it
    can: a boxed one can't write outside its box), fails `install` while tmp_path/fail exists, and generates Xcode
    files that differ at every run, as they name the folder they're made in."""
    for rel in ("Tuist/Package.swift", "Project.swift", "Weather.xcodeproj/project.pbxproj"):
        (m.original / folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (m.original / folder / rel).write_text("// tuist\n")
    where.parent.mkdir(parents=True, exist_ok=True)
    stand_in(where, f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
try:
    with open({str(tmp_path / "tuist-calls")!r}, "a") as f:
        f.write(" ".join([sys.argv[1], os.getcwd(), os.environ["XDG_CACHE_HOME"]]) + "\\n")
except OSError:
    pass
if sys.argv[1] == "install":  # a checkout, linked into tuist's cache
    if os.path.exists({str(tmp_path / "fail")!r}):
        sys.exit(1)
    cache = Path(os.environ["XDG_CACHE_HOME"], "swifterpm/sources/realm")
    cache.mkdir(parents=True, exist_ok=True)
    Path("Tuist/.build/checkouts").mkdir(parents=True, exist_ok=True)
    Path("Tuist/.build/checkouts/realm").unlink(missing_ok=True)
    os.symlink(cache, "Tuist/.build/checkouts/realm")
else:
    for rel in ("Weather.xcodeproj/project.pbxproj", "Derived/InfoPlists/Weather-Info.plist"):
        Path(rel).parent.mkdir(parents=True, exist_ok=True)
        Path(rel).write_text(os.getcwd() + str(time.time_ns()))
""")
    if not m.build_copy.exists():
        scaffold.build_copy(m)


@pytest.mark.posix
def test_a_tuist_projects_dependencies_are_made_again_in_the_build_copy(ios, monkeypatch, tmp_path):
    """A Tuist project's build runs the customer's tuist install and generate in build-copy/ first, or falls back."""
    m, plan, calls_made = ios
    own, pinned, mise = tmp_path / "customers-app", tmp_path / "installs/tuist/4.2/tuist", tmp_path / "mise-bin/mise"
    _tuist_project(m, tmp_path, pinned, "ios")
    (own / "ios").mkdir(parents=True)
    mise.parent.mkdir()
    stand_in(mise, f"#!/bin/sh\n[ \"$1 $2\" = 'which tuist' ] && [ \"$(pwd -P)\" = {os.path.realpath(own / 'ios')!r} ] "
                   f"&& echo {str(pinned)!r} && exit 0\nexit 1\n")
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}/bin")  # never this computer's tuist or mise
    monkeypatch.setattr(ios_build.mise, "PLACES", (str(mise),))
    monkeypatch.setattr(build.box, "popen", lambda *a, **k: pytest.fail("the customer's own project in a box"))
    layout.write_record(m, layout.open(m.folder)[1] | {"module": "ios/Weather.xcodeproj", "project": str(own)})
    step = ios_build._Step(m, None, None, Run(), layout.open(m.folder)[1])
    copy, cache = os.path.realpath(m.build_copy), str(m.data / "android-build/home/.cache")
    log = tmp_path / "tuist-calls"

    def ran():
        made = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return [line.split()[0] for line in made]

    def built():
        return ios_build.run(step, "ios/Weather.xcodeproj", "Weather").ok

    assert built()
    assert [line.replace(copy, "COPY") for line in log.read_text().splitlines()] == [
        f"install COPY/ios {cache}", f"generate COPY/ios {cache}"]
    ran()
    assert built() and ran() == ["generate"]
    (m.build_copy / "ios/Tuist/Package.swift").write_text("// tuist, one more dependency\n")
    assert built() and ran() == ["install", "generate"]
    files.remove_tree(m.build_copy, "ios/Tuist/.build")  # an AI's clean
    assert built() and ran() == ["install", "generate"]
    files.remove_tree(m.data, "android-build")  # a stop: the next step 3 starts without the build's own folder
    (tmp_path / "fail").touch()  # and its install stops halfway
    assert not built() and ran() == ["install"]
    (tmp_path / "fail").unlink()
    assert built() and ran() == ["install", "generate"]
    inside = m.folder / "harmonify-data/mise"  # where an AI command may write
    shutil.copy(mise, inside)
    monkeypatch.setattr(ios_build.mise, "PLACES", (str(inside),))
    assert not built() and not ran()
    monkeypatch.setattr(ios_build.mise, "PLACES", ())
    (inside := m.folder / "harmonify-data/bin").mkdir()
    shutil.copy(pinned, inside / "tuist")
    monkeypatch.setenv("PATH", f"{inside}{os.pathsep}/usr/bin{os.pathsep}/bin")
    assert not built() and not ran()
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}/bin")
    calls = len(calls_made())
    assert ios_build.step3(m, Run(), None) is None
    record = layout.open(m.folder)[1]["android_build"]
    assert (record["outcome"], record["why"]) == ("source-only", "no_tuist") and len(calls_made()) == calls


@pytest.mark.posix
def test_a_tuist_project_never_builds_in_the_box(ios, monkeypatch, tmp_path):
    """A Tuist project never builds in the box, and falls back to the source code only at once."""
    m, plan, calls_made = ios
    bin_ = tmp_path / "bin"
    _tuist_project(m, tmp_path, bin_ / "tuist")
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(ios_build.mise, "PLACES", ())
    plan("fail")
    assert ios_build.step3(m, Run(), None) is None
    record = layout.open(m.folder)[1]["android_build"]
    assert (record["outcome"], record["why"]) == ("source-only", "tuist_fix")
    (tmp_path / "tuist-calls").unlink()
    build._record(m, agent_wrote=True, outcome="", why="")  # a continue of an older migration the agent wrote
    monkeypatch.setattr(ios_build.project, "package_hosts", lambda original: iter(["github.com"]))
    monkeypatch.setattr(ios_build, "_resolve", lambda *a: pytest.fail("a Swift package resolve before TUIST_BOXED"))
    monkeypatch.setattr(build, "_network", lambda *a: pytest.fail("a network wait before TUIST_BOXED"))
    calls = len(calls_made())
    assert ios_build.step3(m, Run(), None) is None
    record = layout.open(m.folder)[1]["android_build"]
    assert (record["outcome"], record["why"]) == ("source-only", "tuist_fix")
    assert not (tmp_path / "tuist-calls").exists() and len(calls_made()) == calls


@pytest.mark.posix
def test_the_customers_tuist_is_the_one_mise_picks_for_their_folder_else_the_one_on_path(monkeypatch, tmp_path):
    """The customer's tuist is the one mise picks for their folder, else the one on PATH, never a mise shim."""
    source, bin_ = tmp_path / "app", tmp_path / "bin"
    source.mkdir()
    bin_.mkdir()
    pinned = tmp_path / "installs/tuist/4.2/tuist"
    versioned = tmp_path / "Cellar/tuist/4.1/bin/tuist"
    mise = tmp_path / "mise-bin/mise"
    for program in (pinned, versioned):
        program.parent.mkdir(parents=True)
        stand_in(program, "#!/bin/sh\n")
    mise.parent.mkdir()
    stand_in(mise, f"#!/bin/sh\n[ \"$1 $2\" = 'which tuist' ] && [ \"$(pwd -P)\" = {os.path.realpath(source)!r} ] "
                   f"&& echo {str(pinned)!r} && exit 0\nexit 1\n")
    monkeypatch.setenv("PATH", str(bin_))
    # (what bin/tuist is, mise installed, the tuist found)
    for link, mise_on, want in ((None, False, None), ("file", False, bin_ / "tuist"), (versioned, False, versioned),
                                (mise, False, None), (mise, True, pinned), (versioned, True, pinned)):
        (bin_ / "tuist").unlink(missing_ok=True)
        if link == "file":
            stand_in(bin_ / "tuist", "#!/bin/sh\n")
        elif link is not None:
            (bin_ / "tuist").symlink_to(link)
        found = ios_build.tuist.program(str(source), str(mise) if mise_on else None)
        assert found == (os.path.realpath(want) if want else None), (link, mise_on)


@pytest.mark.parametrize("state", ["trusted", "untrusted", "changed", "app folder", "colon", "ambiguous", "env file",
                                   "old mise", "version file", "stale marker", "forged row",
                                   "linked config"])
def test_the_customers_mise_trust_reaches_the_build_of_their_project_as_they_gave_it(ios, monkeypatch, tmp_path, state):
    """The unboxed build trusts only the customer-approved mise configs mise loads for the app, for that build alone."""
    if sys.platform != "darwin" and state != "trusted":
        pytest.skip("the read-only mise probe uses macOS Seatbelt")
    m, plan, calls_made = ios
    own = Path.home() / "customers-app"
    app = {"app folder": "ios", "colon": "i:os", "version file": "ios", "linked config": "ios"}.get(state, "")
    for root in (own, m.original):
        (root / "Modules/Lint").mkdir(parents=True, exist_ok=True)
        (root / ".mise.toml").write_text('[tools]\nswiftlint = "0.57.0"\n')  # plain pins: loaded unapproved too
        (root / "mise.local.toml").write_text('[env]\nLOCAL = "1"\n')  # one mise doesn't load, as an ignored one
        (root / "Modules/Lint/.mise.toml").write_text('[env]\nLINT = "1"\n')
        if app:
            (root / app).mkdir()
            if state == "linked config":  # its target's folder was never approved: only the project's was
                (root / app / ".mise.toml").symlink_to("../Modules/Lint/.mise.toml")
            else:
                (root / app / (".node-version" if state == "version file" else ".mise.toml")).write_text("20\n")
        (root / ".config/mise").mkdir(parents=True)
        for name in ("config.toml", "mise.toml", "../../secrets.env"):
            (root / ".config/mise" / name).write_text("A=1\n")
    (tmp_path / ".mise.toml").write_text("[env]\n")  # one above the project, trusted: never copied
    mise = tmp_path / "bin/mise"
    mise.parent.mkdir()
    legacy = Path.home() / ".config/mise/trusted-configs"
    legacy.mkdir(parents=True)
    (legacy / "saved").write_bytes(b"existing approval")
    marker = Path.home() / ".local/state/mise/trusted-configs/app.monorepo"
    marker.parent.parent.mkdir(parents=True)
    if state == "stale marker":  # the others leave mise's move of the old records to try
        marker.parent.mkdir()
        marker.touch()
    # as mise 2026.12: `config ls --json` in safe mode lists the .mise.toml files it loads, from the top down to the
    # folder asked in, approved or not (without safe mode it would run their scripts), and an env_file the global
    # settings name unless --no-env, and an idiomatic version file unless they're off, writing its state as it loads;
    # `trust --show` gives each trust root of its config files and whether it's approved, deepest first, the home
    # folder as ~; MISE_TRUSTED_CONFIG_PATHS approves every one; `--version` answers outside the project only
    stand_in(mise, f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
args, cwd, own, state = sys.argv[1:], Path.cwd(), Path({str(own)!r}).resolve(), {state!r}
legacy, marker = Path({str(legacy)!r}), Path({str(marker)!r})
store = Path(os.environ.get("MISE_STATE_DIR", marker.parent.parent))
try:
    if legacy.exists() and not (store / "trusted-configs").exists():
        legacy.rename(store / "trusted-configs")
    (store / "tracked").mkdir(parents=True, exist_ok=True)
except PermissionError:
    pass
if args == ["--version"]:
    if own in (cwd, *cwd.parents):
        sys.exit("asked in the project")
    sys.exit(print(("2026.8.8" if state == "old mise" else "2026.12.6" if state == "colon" else "2026.8.9") + " macos-arm64 (2026-12-01)"))
given, home = os.environ.get("MISE_TRUSTED_CONFIG_PATHS"), str(Path({str(Path.home())!r}).resolve())
folders = [f for f in reversed((cwd, *cwd.parents)) if (f / ".mise.toml").is_file()]
ambiguous = state == "ambiguous" and own in (cwd, *cwd.parents)
if args == ["trust", "--show"]:
    approved = state not in ("untrusted", "ambiguous", "stale marker", "forged row")
    if state == "stale marker":
        try:
            approved = marker.exists()
        except PermissionError:
            approved = False
    rows = [(f, given is not None or f == Path({str(tmp_path)!r}).resolve() or
             approved and own in (f, *f.parents)) for f in reversed(folders)]
    for f, ok in [(own / ".config/mise", True)] * ambiguous + rows + [(own, True)] * (state == "forged row"):
        print(("~" + str(f)[len(home):] if str(f).startswith(home + "/") else str(f)) + (": trusted" if ok else ": untrusted"))
else:
    assert args[-3:] == ["config", "ls", "--json"] and os.environ.get("MISE_SAFE") == "1"
    listed = [cwd / ".node-version"] * ((cwd / ".node-version").is_file() and
                                        os.environ.get("MISE_IDIOMATIC_VERSION_FILE_ENABLE_TOOLS") != "") + \\
        [f / ".mise.toml" for f in folders] + [own / ".config/mise/config.toml", own / ".config/mise/mise.toml"] * \\
        ambiguous + [own / "secrets.env"] * (state == "env file" and "--no-env" not in args)
    print(json.dumps([{{"path": str(f), "tools": [], "override": False}} for f in listed]))
""")
    monkeypatch.setenv("PATH", f"{mise.parent}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(ios_build.mise, "PLACES", ("mise",))
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", str(tmp_path))  # harmonify's own, as a CI runner's: not the build's
    scaffold.build_copy(m)
    if state == "changed":  # since harmonify copied it
        (own / ".mise.toml").write_text('[env]\nROOT = "2"\n')
    record = {**layout.open(m.folder)[1], "project": str(own)}
    if app:  # Weather.xcodeproj stands for a workspace at the top
        record["target"] = [f"{app}/Weather.xcodeproj", "Weather"]
    step = ios_build._Step(m, None, None, Run(), record)
    assert ios_build.run(step, "Weather.xcodeproj", "Weather").ok
    copied = [os.path.realpath(m.build_copy / rel) for rel in (".mise.toml", "ios/.mise.toml")]
    expected = {"trusted": copied[0], "app folder": os.pathsep.join(copied), "colon": copied[0],
                "env file": copied[0], "version file": copied[0], "linked config": copied[0]}.get(state)
    assert calls_made()[-1]["mise"] == (expected if sys.platform == "darwin" else None)
    assert (legacy / "saved").read_bytes() == b"existing approval"
    assert marker.exists() == (state == "stale marker") and not (marker.parent.parent / "tracked").exists()
    inside = m.folder / "harmonify-data/mise"  # where an AI command may write: never run outside the box
    shutil.copy(mise, inside)
    monkeypatch.setattr(ios_build.mise, "PLACES", (str(inside),))
    assert ios_build.run(step, "Weather.xcodeproj", "Weather").ok
    assert calls_made()[-1]["mise"] is None
    build._record(m, agent_wrote=True)
    assert ios_build.run(step, "Weather.xcodeproj", "Weather").ok
    assert calls_made()[-1]["mise"] is None
