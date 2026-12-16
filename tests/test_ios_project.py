import json
import os
import plistlib
import sys
from pathlib import Path

import pytest

from harmonify import config
from harmonify.android.project import HIDDEN, Project, Variant
from harmonify.ios import project
from harmonify.toolchain import xcode

APP = {"PRODUCT_TYPE": "com.apple.product-type.application", "SUPPORTED_PLATFORMS": "iphoneos iphonesimulator",
       "PRODUCT_BUNDLE_IDENTIFIER": "com.niazoff.Weather", "PRODUCT_NAME": "Weather", "FULL_PRODUCT_NAME": "Weather.app",
       "IPHONEOS_DEPLOYMENT_TARGET": "13.0", "TARGET_NAME": "Weather",  # Xcode 26.3, niazoff/Weather (no MARKETING_VERSION)
       "PROJECT_FILE_PATH": "ios/Weather.xcodeproj"}  # the fake puts it in the mirror
TESTS = {"PRODUCT_TYPE": "com.apple.product-type.bundle.unit-test", "SUPPORTED_PLATFORMS": "iphoneos iphonesimulator"}
MAC = {"PRODUCT_TYPE": "com.apple.product-type.application", "SUPPORTED_PLATFORMS": "macosx",
       "PRODUCT_BUNDLE_IDENTIFIER": "com.x.mac", "TARGET_NAME": "Mac"}
SHARE = {"PRODUCT_TYPE": "com.apple.product-type.app-extension", "SUPPORTED_PLATFORMS": "iphoneos iphonesimulator",
         "TARGET_NAME": "Share"}
WATCH = {"PRODUCT_TYPE": "com.apple.product-type.application", "SUPPORTED_PLATFORMS": "watchos watchsimulator",
         "TARGETED_DEVICE_FAMILY": "4", "PRODUCT_BUNDLE_IDENTIFIER": "com.niazoff.Weather.watchkitapp",
         "TARGET_NAME": "Watch"}  # Xcode 27.1, Tiny's TinyWatch scheme (26.6 found no destination for it)


def _xcode(monkeypatch, listing, schemes, fail=None):
    """xcodebuild answered from `listing` (-list) and `schemes` (scheme -> its targets' build settings); `fail`: -list
    exits 74 with that error line."""
    calls = []

    def run(argv, developer, cwd):
        calls.append((argv, cwd))
        if "-list" in argv:
            return (74, "", f"xcodebuild: error: {fail}\n") if fail else (0, json.dumps(listing), "")
        mirror = Path(argv[argv.index("-derivedDataPath") + 1]).parent / "app"
        settings = [b | {"PROJECT_FILE_PATH": str(mirror / b["PROJECT_FILE_PATH"])} if "PROJECT_FILE_PATH" in b else b
                    for b in schemes[argv[argv.index("-scheme") + 1]]]
        if "-sdk" in argv:  # Xcode 26.2 on NetNewsWire: with -sdk iphonesimulator a Mac app says it supports it too
            settings = [b | {"SUPPORTED_PLATFORMS": "iphoneos iphonesimulator"} for b in settings]
        if "-destination" not in argv:  # Xcode 27.2 on CalendarApp: an iOS app with Mac Catalyst on answers for the Mac
            settings = [b | {"IS_MACCATALYST": "YES", "SUPPORTED_PLATFORMS": "macosx macosx",
                             "PRODUCT_BUNDLE_IDENTIFIER": f"maccatalyst.{b['PRODUCT_BUNDLE_IDENTIFIER']}"}
                        if b.get("SUPPORTS_MACCATALYST") == "YES" else b for b in settings]
        return 0, json.dumps([{"target": b.get("TARGET_NAME", f"T{i}"), "action": "build", "buildSettings": b}
                              for i, b in enumerate(settings)]), ""

    monkeypatch.setattr(project, "_xcodebuild", run)
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26))
    return calls


@pytest.mark.posix  # a faked macOS: Xcode's paths are POSIX paths
def test_ios_project_from_list_and_settings(monkeypatch, tmp_path):
    """One choice per iOS app, its own scheme, never an extension's, a Mac app's or a Watch app's; project and target kept."""
    marker = tmp_path / "ios/Weather.xcodeproj"
    listing = {"project": {"name": "Weather", "schemes": ["Mac", "Share Extension", "Watch", "Weather", "Widget",
                                                          "WeatherTests", "All"]}}
    calls = _xcode(monkeypatch, listing, {"Mac": [MAC], "Share Extension": [SHARE, APP], "Widget": [SHARE, APP],
                                          "Watch": [WATCH],
                                          "Weather": [APP | {"MARKETING_VERSION": "1.2"}, TESTS], "WeatherTests": [TESTS],
                                          "All": [MAC, APP]})  # an "All" scheme: the Mac app listed first
    xc, t = "ios/Weather.xcodeproj", ("ios/Weather.xcodeproj", "Weather")
    assert project.read(tmp_path, marker) == Project(tmp_path, (
        Variant(xc, "Weather", "com.niazoff.Weather", "", "1.2", t, title="Weather"),
        Variant(xc, "Mac", "com.x.mac", "", None, offer=project.MAC),
        Variant(xc, "Share Extension", "com.niazoff.Weather", "", None, t, title="Weather", offer=HIDDEN),
        Variant(xc, "Widget", "com.niazoff.Weather", "", None, t, title="Weather", offer=HIDDEN),
        Variant(xc, "All", "com.niazoff.Weather", "", None, t, title="Weather", offer=HIDDEN)), "Weather")
    for argv, _ in calls:  # Xcode reads a mirror of the project's Xcode files, never the user's folder
        assert argv[argv.index("-project") + 1].endswith("/ios/Weather.xcodeproj")
        assert "/harmonify-xcode-" in argv[argv.index("-project") + 1]
    settings = [a for a, _ in calls if "-showBuildSettings" in a]
    assert all("-clonedSourcePackagesDirPath" in a and "-derivedDataPath" in a
               for a in settings)  # packages and build data in the mirror's own folders
    # the Debug configuration's settings (its bundle ID): what step 3 builds
    assert all(a[a.index("-configuration") + 1] == "Debug" for a in settings if "-configuration" in a) and settings \
        and all("-configuration" in a for a in settings)


@pytest.mark.posix
def test_an_apps_own_scheme_wins_over_an_extensions_listed_first(monkeypatch, tmp_path):
    """With no scheme named after the app, the one that builds no extension wins, though listed after the extension's."""
    app = APP | {"TARGET_NAME": "Weather iOS"}
    _xcode(monkeypatch, {"project": {"name": "Weather", "schemes": ["Weather Share Extension", "Weather-iOS"]}},
           {"Weather Share Extension": [SHARE, app], "Weather-iOS": [app]})
    got = project.read(tmp_path, tmp_path / "ios/Weather.xcodeproj").variants
    assert [(v.name, v.offer) for v in got] == [("Weather-iOS", project.PICK), ("Weather Share Extension", HIDDEN)]


def test_display_name_is_the_label(monkeypatch, tmp_path):
    _xcode(monkeypatch, {"workspace": {"name": "App", "schemes": ["App"]}},
           {"App": [APP | {"INFOPLIST_KEY_CFBundleDisplayName": "Sky"}]})
    got = project.read(tmp_path, tmp_path / "App.xcworkspace")
    assert got.label == "Sky" and got.variants[0].version_name is None
    assert got.variants[0].shown("App") == "Sky (com.niazoff.Weather)"  # the pick menu names the app, not the scheme


def test_an_ios_app_with_mac_catalyst_is_read_as_the_simulator_builds_it(monkeypatch, tmp_path):
    """An iPhone app with Mac Catalyst on is offered with the Simulator build's bundle ID, never the Catalyst one."""
    calendar = APP | {"SUPPORTS_MACCATALYST": "YES", "PRODUCT_BUNDLE_IDENTIFIER": "ck.Calendar",
                      "PRODUCT_NAME": "Calendar", "TARGET_NAME": "Calendar", "PROJECT_FILE_PATH": "Calendar.xcodeproj"}
    _xcode(monkeypatch, {"project": {"schemes": ["Calendar"]}}, {"Calendar": [calendar]})
    assert project.read(tmp_path, tmp_path / "Calendar.xcodeproj").variants == (
        Variant("Calendar.xcodeproj", "Calendar", "ck.Calendar", "", None, ("Calendar.xcodeproj", "Calendar"),
                title="Calendar"),)


@pytest.mark.posix  # a faked macOS: Xcode's paths are POSIX paths
def test_workspace_flag(monkeypatch, tmp_path):
    calls = _xcode(monkeypatch, {"workspace": {"schemes": ["App"]}}, {"App": [APP]})
    project.read(tmp_path, tmp_path / "App.xcworkspace")
    assert all(a[a.index("-workspace") + 1].endswith("/App.xcworkspace") for a, _ in calls)



@pytest.mark.posix  # a faked macOS: Xcode's paths are POSIX paths
def test_a_workspaces_packages_are_resolved_for_its_scheme(monkeypatch, tmp_path):
    """A workspace's packages are resolved for its scheme: xcodebuild refuses -resolvePackageDependencies without one."""
    def xcodebuild(argv, developer, cwd, timeout=None):
        if "-workspace" in argv and "-scheme" not in argv:
            return 65, "", ("xcodebuild: error: If you specify a workspace then you must also specify a scheme.  "
                            "Use -list to see the schemes in this workspace.\n")
        return 0, "", ""

    monkeypatch.setattr(project, "_xcodebuild", xcodebuild)
    (tmp_path / "App.xcworkspace").mkdir()
    assert project.resolve(tmp_path, tmp_path / "App.xcworkspace", "App", tmp_path / "packages", "/dev", 60) == ""

@pytest.mark.posix  # a faked macOS: Xcode's paths are POSIX paths
def test_swift_package_reads_its_folder(monkeypatch, tmp_path):
    calls = _xcode(monkeypatch, {"workspace": {"schemes": ["App"]}}, {"App": [APP]})
    got = project.read(tmp_path, tmp_path / "pkg/Package.swift")
    assert got.variants[0].module == "pkg/Package.swift"
    assert all(cwd.endswith("/pkg") and "/harmonify-xcode-" in cwd and "-project" not in a for a, cwd in calls)


def test_macos_only_scheme_is_no_ios_app(monkeypatch, tmp_path):
    """A Mac app (Flutter's macos/, react-native-macos) or only tests: refused, never built for the Simulator."""
    _xcode(monkeypatch, {"project": {"schemes": ["Mac", "Tests"]}}, {"Mac": [MAC], "Tests": [TESTS]})
    with pytest.raises(config.ConfigError) as e:
        project.read(tmp_path, tmp_path / "macos/Runner.xcodeproj")
    assert e.value.key == "migrate.no_ios_app" and e.value.params == {"path": tmp_path / "macos/Runner.xcodeproj"}


def test_a_device_only_app_is_offered_for_the_iphone(monkeypatch, tmp_path):
    """An app that builds only for a real device is offered for the iPhone, never the Simulator."""
    _xcode(monkeypatch, {"project": {"schemes": ["Weather"]}}, {"Weather": [APP | {"SUPPORTED_PLATFORMS": "iphoneos"}]})
    with pytest.raises(config.ConfigError) as e:
        project.read(tmp_path, tmp_path / "ios/Weather.xcodeproj")
    assert e.value.key == "migrate.no_ios_app"
    picked = project.read(tmp_path, tmp_path / "ios/Weather.xcodeproj", "iphone").variants
    assert [v.offer for v in picked] == [project.PICK]


def test_reading_needs_xcode(monkeypatch, tmp_path):
    monkeypatch.setattr(xcode, "installed", lambda: None)
    with pytest.raises(config.ConfigError) as e:
        project.read(tmp_path, tmp_path / "A.xcodeproj")
    assert e.value.key == "migrate.ios_needs_xcode"


def test_reads_a_mirror_never_the_users_folder(monkeypatch, tmp_path):
    """Xcode writes while it reads, so it reads a mirror of the Xcode files, and the mirror's DerivedData is removed."""
    root = tmp_path / "app"
    for name in ("ios/W.xcodeproj/project.pbxproj", "ios/Config/Base.xcconfig", "ios/W/App.swift", "ios/Package.resolved"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x")
    derived = tmp_path / "DerivedData"
    (derived / "Other-abc").mkdir(parents=True)
    monkeypatch.setattr(project, "DERIVED", derived)
    seen = {}

    def run(argv, developer, cwd):
        where = Path(argv[argv.index("-project") + 1])
        seen["files"] = sorted(p.relative_to(where.parents[1]).as_posix() for p in where.parents[1].rglob("*")
                               if p.is_file())
        mine = derived / "W-xyz"
        mine.mkdir(exist_ok=True)
        (mine / "info.plist").write_bytes(plistlib.dumps({"WorkspacePath": str(where)}))
        (where / "project.xcworkspace").mkdir(exist_ok=True)  # what Xcode writes into the bundle
        if "-list" in argv:
            return 0, json.dumps({"project": {"schemes": ["W"]}}), ""
        return 0, json.dumps([{"target": "W", "buildSettings": APP}]), ""

    monkeypatch.setattr(project, "_xcodebuild", run)
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26))
    assert project.read(root, root / "ios/W.xcodeproj").variants[0].module == "ios/W.xcodeproj"
    assert seen["files"] == ["ios/Config/Base.xcconfig", "ios/Package.resolved", "ios/W.xcodeproj/project.pbxproj"]
    assert not (root / "ios/W.xcodeproj/project.xcworkspace").exists()  # the user's bundle untouched
    assert sorted(p.name for p in derived.iterdir()) == ["Other-abc"]  # only the mirror's DerivedData removed


def test_the_mirror_holds_a_local_packages_targets(tmp_path):
    """The mirror holds a local package's Sources/ and Tests/, which SwiftPM needs, but no build output or app sources."""
    root = tmp_path / "app"
    for name in ("W.xcodeproj/project.pbxproj", "W/App.swift", "Packages/Core/Package.swift",
                 "Packages/Core/Sources/Core/Core.swift", "Packages/Core/Tests/CoreTests/T.swift",
                 "Packages/Core/.build/debug/x.o"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x")
    project._mirror(root, tmp_path / "m")
    assert sorted(p.relative_to(tmp_path / "m").as_posix() for p in (tmp_path / "m").rglob("*") if p.is_file()) == [
        "Packages/Core/Package.swift", "Packages/Core/Sources/Core/Core.swift", "Packages/Core/Tests/CoreTests/T.swift",
        "W.xcodeproj/project.pbxproj"]


@pytest.mark.parametrize("label, copied", [
    ('path: "Code/Foo"', ["Code/Foo/Foo.swift"]),  # the first name of the label, as a folder
    ('path : "./Code/Foo"', ["Code/Foo/Foo.swift"]),
    ('path: "Unused/../Code/Foo"', ["Code/Foo/Foo.swift"]),  # SwiftPM normalises the path first
    ('path: "Bin.xcframework.zip"', ["Bin.xcframework.zip"]),  # a local binary target's file
    # the package folder: all but NOT_THE_PROJECT
    ('path: "."', ["Bin.xcframework.zip", "Code/Foo/Foo.swift", "README.md"]),
    ('path: ""', ["Bin.xcframework.zip", "Code/Foo/Foo.swift", "README.md"]),
    ('path: base + "/Foo"', ["Bin.xcframework.zip", "Code/Foo/Foo.swift", "README.md"]),  # not a plain string
    ('path: "Co" + "de/Foo"', ["Bin.xcframework.zip", "Code/Foo/Foo.swift", "README.md"]),
    ('path: "Linked"', []), ('path: "../outside"', []), ('path: "/Code"', []),  # never a link, up or absolute
    ('dependencies: [.package(path: "Code")]', [])])  # another package's path, no target's own
def test_the_mirror_holds_what_a_targets_own_path_names(tmp_path, label, copied):
    """The mirror holds the folder or file a target's own `path:` names; a link, `..` or an absolute path takes nothing."""
    root = tmp_path / "app"
    for name in ("Kit/README.md", "Kit/Code/Foo/Foo.swift", "Kit/Bin.xcframework.zip", "Kit/Sources/Kit/Kit.swift",
                 "Kit/Pods/P/p.swift", "Kit/node_modules/n/n.js",
                 "outside/Bar.swift"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x")
    (root / "Kit/Package.swift").write_text(f'let package = Package(name: "Kit", targets: [.target(name: "Foo", {label})])')
    (root / "Kit/Linked").symlink_to(root / "outside")
    project._mirror(root, tmp_path / "m")
    assert sorted(p.relative_to(tmp_path / "m/Kit").as_posix() for p in (tmp_path / "m/Kit").rglob("*")
                  if p.is_file() and p.name != "Package.swift") == sorted([*copied, "Sources/Kit/Kit.swift"])


@pytest.mark.posix  # a faked macOS: Xcode's paths are POSIX paths
@pytest.mark.parametrize("module, made", [
    ("Package.swift", "Spring_Kit"),  # Xcode 27: the package's own name, as -list gives the workspace's
    ("My App.swiftpm/Package.swift", "My_App"),  # Xcode 26: a .swiftpm package's folder, without .swiftpm
    ("My App.swiftpm/Package.swift", "My_App.swiftpm"),
    ("Package.swift", "app"),  # Xcode 26: a root package's folder, the mirror's "app"
])
def test_a_packages_derived_data_folder_is_swept_whatever_xcode_names_it(monkeypatch, tmp_path, module, made):
    """The mirror's package DerivedData folder is swept whether Xcode names it after the folder or the package."""
    root = tmp_path / "Apps"
    (root / module).parent.mkdir(parents=True, exist_ok=True)
    (root / module).write_text('let package = Package(name: "Spring Kit")')
    derived = tmp_path / "DerivedData"
    derived.mkdir()
    monkeypatch.setattr(project, "DERIVED", derived)

    def run(argv, developer, cwd):
        (derived / f"{made}-abc123/Logs").mkdir(parents=True, exist_ok=True)
        if "-list" in argv:
            return 0, json.dumps({"workspace": {"name": "Spring Kit", "schemes": ["Spring"]}}), ""
        return 0, json.dumps([{"target": "Spring", "buildSettings": APP}]), ""

    monkeypatch.setattr(project, "_xcodebuild", run)
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26))
    project.read(root, root / module)
    assert list(derived.iterdir()) == []


def test_the_mirror_never_copies_a_link(tmp_path):
    """A linked bundle, a linked .xcconfig or a link inside a bundle would let xcodebuild read outside the project."""
    outside = tmp_path / "outside"
    (outside / "Evil.xcodeproj").mkdir(parents=True)
    (outside / "Evil.xcodeproj/project.pbxproj").write_text("x")
    (outside / "Secret.xcconfig").write_text("x")
    root = tmp_path / "app"
    (root / "W.xcodeproj").mkdir(parents=True)
    (root / "W.xcodeproj/project.pbxproj").write_text("x")
    (root / "Evil.xcodeproj").symlink_to(outside / "Evil.xcodeproj")
    (root / "Base.xcconfig").symlink_to(outside / "Secret.xcconfig")
    (root / "W.xcodeproj/Inner.xcconfig").symlink_to(outside / "Secret.xcconfig")
    mirror = tmp_path / "mirror"
    project._mirror(root, mirror)
    assert (mirror / "W.xcodeproj/project.pbxproj").is_file()
    for name in ("Evil.xcodeproj", "Base.xcconfig", "W.xcodeproj/Inner.xcconfig"):
        assert not os.path.lexists(mirror / name), name


PLAYGROUND = """let package = Package(name: "Spring", products: [
    .iOSApplication(name: "Spring It", targets: ["AppModule"],
                    supportedInterfaceOrientations: [.portraitUpsideDown(.when(deviceFamilies: [.pad]))],
                    bundleIdentifier: "dev.x.spring", displayVersion: "1.2")
], targets: [.executableTarget(name: "AppModule", path: ".")])"""
ONE = {"Spring": []}  # Xcode names the scheme after the package, not the product (CoreMLCompiler.swiftpm)


@pytest.mark.posix  # a faked macOS: Xcode's paths are POSIX paths
@pytest.mark.parametrize("folder, manifest, schemes, read", [
    ("Spring.swiftpm", PLAYGROUND, ONE, [("Spring", "dev.x.spring", "1.2", "Spring It")]),
    # the UIKit app's form: Xcode makes the bundle ID when the app builds
    ("Spring.swiftpm", PLAYGROUND.replace('bundleIdentifier: "dev.x.spring", ', ""), ONE,
     [("Spring", None, "1.2", "Spring It")]),
    # DevToys' form: the product added where AppleProductTypes exists
    ("Spring.swiftpm", 'let package = Package(name: "Spring", products: [])\n#if canImport(AppleProductTypes)\n'
                       'package.products += [.iOSApplication(name: "Spring", bundleIdentifier: "dev.x.spring")]\n#endif',
     ONE, [("Spring", "dev.x.spring", None, "Spring")]),
    ("Spring.swiftpm", PLAYGROUND.replace('"dev.x.spring"', '"dev.x" + ".spring"'), ONE,
     [("Spring", None, "1.2", "Spring It")]),  # not a plain string: not read
    # a scheme that isn't the app (a library's, a test bundle's) never takes it, listed first or not
    ("Spring.swiftpm", PLAYGROUND, {"SpringKit": [TESTS], "Spring": []}, [("Spring", "dev.x.spring", "1.2", "Spring It")]),
    ("Spring.swiftpm", PLAYGROUND.replace("products: [", 'products: [.iOSApplication(name: "B"), '), ONE,
     "migrate.swiftpm_several"),
    ("Spring.swiftpm", '.library(name: "Spring")', ONE, "migrate.no_ios_app"),  # a package, not an app
    ("Spring", PLAYGROUND, ONE, "migrate.no_ios_app"),  # Xcode builds no .app outside a .swiftpm folder
])
def test_a_swift_playgrounds_app_is_read_from_its_manifest(monkeypatch, tmp_path, folder, manifest, schemes, read):
    """A Swift Playgrounds app is read from its manifest's one `.iOSApplication` product: Xcode gives it no settings."""
    root = tmp_path / folder
    root.mkdir()
    (root / "Package.swift").write_text(manifest if "Package(" in manifest else
                                        f'let package = Package(name: "Spring", products: [{manifest}])')
    _xcode(monkeypatch, {"workspace": {"schemes": list(schemes)}}, schemes)
    if isinstance(read, str):
        with pytest.raises(config.ConfigError) as e:
            project.read(root, root / "Package.swift")
        assert e.value.key == read
    else:
        p = project.read(root, root / "Package.swift")
        assert [(v.name, v.app_id, v.version_name, v.title) for v in p.variants] == read
        assert p.label == read[0][3]


def test_a_failed_read_says_why(monkeypatch, tmp_path):
    _xcode(monkeypatch, {}, {}, fail="Could not resolve package dependencies: github.com unreachable")
    with pytest.raises(config.ConfigError) as e:
        project.read(tmp_path, tmp_path / "A.xcodeproj")
    assert e.value.key == "migrate.ios_read_failed"
    assert e.value.params["error"] == "Could not resolve package dependencies: github.com unreachable"


def test_pod_schemes_are_never_read(monkeypatch, tmp_path):
    """A CocoaPods workspace's pod schemes are never read, only the app's own."""
    pods = tmp_path / "Pods/Pods.xcodeproj"
    for name in ("xcshareddata/xcschemes/Pods-App.xcscheme", "xcuserdata/me.xcuserdatad/xcschemes/Alamofire.xcscheme"):
        (pods / name).parent.mkdir(parents=True, exist_ok=True)
        (pods / name).write_text("<Scheme/>")
    (tmp_path / "App.xcworkspace").mkdir()
    calls = _xcode(monkeypatch, {"workspace": {"schemes": ["Alamofire", "App", "Pods-App"]}},
                   {"App": [APP], "Alamofire": [TESTS], "Pods-App": [TESTS]})
    assert [v.name for v in project.read(tmp_path, tmp_path / "App.xcworkspace").variants] == ["App"]
    assert [a[a.index("-scheme") + 1] for a, _ in calls if "-scheme" in a] == ["App"]


@pytest.mark.skipif(sys.platform == "win32", reason="a process group and a shell script: POSIX only")
def test_a_timeout_ends_xcodebuilds_children_too(monkeypatch, tmp_path):
    """A read that times out ends xcodebuild's children, such as SwiftPM's git fetches, with it."""
    import select
    import subprocess

    script = tmp_path / "xcodebuild"
    script.write_text("#!/bin/sh\nsleep 30 &\necho started\nwait\n")
    script.chmod(0o755)
    monkeypatch.setattr(project, "XCODEBUILD", str(script))
    communicate, cleaned = subprocess.Popen.communicate, []

    def wait(self, input=None, timeout=None):
        if not hasattr(self, "timed_out"):  # the read's own wait: it times out once the stand-in's child runs
            ready = select.select([self.stdout], [], [], 30)[0]
            self.timed_out = self.stdout.readline() if ready else ""
            if self.timed_out != "started\n":
                pytest.fail("the stand-in xcodebuild never said its child started")
            raise subprocess.TimeoutExpired(self.args, timeout)
        out = communicate(self, input, timeout)  # the cleanup's wait: returns once nothing holds the output
        cleaned.append(self.returncode)
        return out

    monkeypatch.setattr(subprocess.Popen, "communicate", wait)
    code, _, err = project._xcodebuild(["-list"], "/Applications/Xcode.app/Contents/Developer", None)
    assert code == 1 and "didn't answer" in err
    assert cleaned, "the cleanup's wait never returned: it was skipped, or xcodebuild's child kept the output open"


def test_a_project_name_with_a_space_is_swept_as_xcode_names_it(monkeypatch, tmp_path):
    """Xcode names the DerivedData folder of "Off Day.xcodeproj" Off_Day-<hash>: that one goes too."""
    derived = tmp_path / "DerivedData"
    (derived / "Off_Day-old").mkdir(parents=True)  # the user's own, from before the read
    monkeypatch.setattr(project, "DERIVED", derived)
    before = project._derived()
    (derived / "Off_Day-new").mkdir()
    (derived / "Offline-new").mkdir()  # another project that only starts alike
    project._sweep_derived(before, {"Off Day"}, str(tmp_path / "mirror"))
    assert sorted(p.name for p in derived.iterdir()) == ["Off_Day-old", "Offline-new"]


def test_the_users_xcode_folder_made_during_the_read_is_kept(monkeypatch, tmp_path):
    """A DerivedData folder the user's own Xcode makes during the read is kept: its info.plist names their workspace."""
    derived, mirror = tmp_path / "DerivedData", tmp_path / "harmonify-xcode-x"
    derived.mkdir()
    monkeypatch.setattr(project, "DERIVED", derived)
    before = project._derived()
    for d, where in (("W-user", tmp_path / "W/W.xcodeproj"), ("W-mirror", mirror / "app/W.xcodeproj")):
        (derived / d).mkdir()
        (derived / d / "info.plist").write_bytes(plistlib.dumps({"WorkspacePath": str(where)}))
    (derived / "W-cut").mkdir()
    (derived / "W-cut/info.plist").write_bytes(b"<?xml")  # unreadable: kept
    project._sweep_derived(before, {"W"}, str(mirror))
    assert sorted(p.name for p in derived.iterdir()) == ["W-cut", "W-user"]
