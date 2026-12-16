"""On a Mac with Xcode 27 or later, the real xcodebuild reads, builds in harmonify's build box, and harmonify scans a
tiny SwiftUI app with a Watch app beside it (tests/fixtures/ios/Tiny). Skipped elsewhere, except with
HARMONIFY_REQUIRE_XCODE=1, where a missing Xcode fails."""

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify.ios import anchors, build, project
from harmonify.system import box
from harmonify.toolchain import xcode

TINY = Path(__file__).parent / "fixtures" / "ios" / "Tiny"
REAL = xcode._run, xcode.APPLICATIONS  # conftest hides this Mac's Xcode from every test: this one gets it back
POPEN = box.popen  # the real box: conftest stands a pass-through in for every other test
# a framework target, Kit, in Tiny's project (Xcode 16's synchronized folder Kit/), which the app links
KIT = """K1 = {isa = PBXFileReference; explicitFileType = wrapper.framework; includeInIndex = 0; path = Kit.framework;
 sourceTree = BUILT_PRODUCTS_DIR; };
K2 = {isa = PBXFileSystemSynchronizedRootGroup; path = Kit; sourceTree = "<group>"; };
K4 = {isa = PBXSourcesBuildPhase; buildActionMask = 2147483647; files = (); runOnlyForDeploymentPostprocessing = 0; };
K5 = {isa = PBXFrameworksBuildPhase; buildActionMask = 2147483647; files = (); runOnlyForDeploymentPostprocessing = 0; };
K6 = {isa = PBXNativeTarget; buildConfigurationList = K7; buildPhases = (K4, K5, ); buildRules = (); dependencies = ();
 fileSystemSynchronizedGroups = (K2, ); name = Kit; productName = Kit; productReference = K1;
 productType = "com.apple.product-type.framework"; };
K7 = {isa = XCConfigurationList; buildConfigurations = (K10, K11, ); defaultConfigurationIsVisible = 0;
 defaultConfigurationName = Release; };
K8 = {isa = PBXTargetDependency; target = K6; targetProxy = K9; };
K9 = {isa = PBXContainerItemProxy; containerPortal = A1000000000000000000000A; proxyType = 1; remoteGlobalIDString = K6;
 remoteInfo = Kit; };
K10 = {isa = XCBuildConfiguration; buildSettings = {PRODUCT_NAME = "$(TARGET_NAME)"; PRODUCT_BUNDLE_IDENTIFIER =
 dev.harmonify.kit; GENERATE_INFOPLIST_FILE = YES; DEFINES_MODULE = YES; SKIP_INSTALL = YES; MARKETING_VERSION = 1.0;
 CURRENT_PROJECT_VERSION = 1; }; name = Debug; };
K11 = {isa = XCBuildConfiguration; buildSettings = {PRODUCT_NAME = "$(TARGET_NAME)"; PRODUCT_BUNDLE_IDENTIFIER =
 dev.harmonify.kit; GENERATE_INFOPLIST_FILE = YES; DEFINES_MODULE = YES; SKIP_INSTALL = YES; MARKETING_VERSION = 1.0;
 CURRENT_PROJECT_VERSION = 1; }; name = Release; };
"""

USABLE = sys.platform == "darwin" and (found := xcode.installed()) is not None and found.major >= xcode.BOX_MAJOR
REQUIRED = os.environ.get("HARMONIFY_REQUIRE_XCODE") == "1"  # then no usable Xcode fails the test

pytestmark = [pytest.mark.xcode, pytest.mark.skipif(not (USABLE or REQUIRED), reason="needs Xcode 27 or later on a Mac")]


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch, isolate):
    # The unboxed metadata read also starts SwiftPM. Foundation uses the account's real home unless this is set,
    # even when HOME points at a test folder. Create it before project.read, not just before the boxed build.
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CFFIXED_USER_HOME", str(home))


def test_a_tiny_swiftui_app_reads_builds_and_scans(tmp_path, monkeypatch):
    assert USABLE, "HARMONIFY_REQUIRE_XCODE=1 needs Xcode 27 or later, opened once with its licence accepted"
    monkeypatch.setattr(xcode, "_run", REAL[0])
    monkeypatch.setattr(xcode, "APPLICATIONS", REAL[1])
    root = tmp_path / "Tiny"
    shutil.copytree(TINY, root)
    marker = root / "Tiny.xcodeproj"
    # an App Group and someone else's team, as a real app has: the build still needs no Apple Account
    (root / "Tiny/Tiny.entitlements").write_bytes(plistlib.dumps(
        {"com.apple.security.application-groups": ["group.dev.harmonify.tiny"]}))
    pbx = marker / "project.pbxproj"
    pbx.write_text(pbx.read_text().replace(
        "PRODUCT_BUNDLE_IDENTIFIER = dev.harmonify.tiny;",
        "PRODUCT_BUNDLE_IDENTIFIER = dev.harmonify.tiny; CODE_SIGN_ENTITLEMENTS = Tiny/Tiny.entitlements; "
        "CODE_SIGN_STYLE = Automatic; DEVELOPMENT_TEAM = ABCDE12345;"))

    proj = project.read(root, marker)
    assert [(v.module, v.name, v.app_id, v.target) for v in proj.variants] == [  # never the Watch app: no iOS app
        ("Tiny.xcodeproj", "Tiny", "dev.harmonify.tiny", ("Tiny.xcodeproj", "Tiny"))]

    argv, cwd = build.command(marker, "Tiny", tmp_path / "dd")
    developer = xcode.installed().developer
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "USER")} | {"DEVELOPER_DIR": developer}
    (tmp_path / "home/tmp").mkdir(parents=True)
    (tmp_path / "dd").mkdir()
    policy = build.box_policy(root, tmp_path / "dd", tmp_path / "home", developer, env, (), cwd)
    p = POPEN(policy, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=900)[0].decode("utf-8", "replace")
    assert p.returncode == 0 and build.SUCCEEDED in out, out[-4000:]
    app = tmp_path / "dd" / build.PRODUCTS / "Tiny.app"
    assert plistlib.loads((app / "Info.plist").read_bytes())["CFBundleIdentifier"] == "dev.harmonify.tiny"
    # the Simulator reads them from the executable's __TEXT,__entitlements: an app without them crashes on opening
    # its App Group container
    assert b"<string>group.dev.harmonify.tiny</string>" in (app / "Tiny").read_bytes()
    assert (app / "Assets.car").is_file()  # its asset catalog: actool and its agent, which ask for a temp folder

    # A build's own program can't reach the Simulator's services, even signed as one of Apple's compilers.
    source, query = root / "query.c", root / "ibtoold"
    source.write_text('#include <stdio.h>\n#include <servers/bootstrap.h>\n'
                      'int main(int n, char **v) { for (int i=1; i<n; i++) { mach_port_t p; '
                      'printf("%d\\n", bootstrap_look_up(bootstrap_port, v[i], &p)); } return 0; }\n')
    subprocess.run(["/usr/bin/xcrun", "clang", str(source), "-o", str(query)], check=True, capture_output=True)
    subprocess.run(["/usr/bin/codesign", "-s", "-", "--identifier", "com.apple.ibtool", str(query)],
                   check=True, capture_output=True)
    probe = POPEN(policy, [str(query), "com.apple.CoreSimulator.CoreSimulatorService",
                          "com.apple.CoreSimulator.simdiskimaged", "com.apple.CoreSimulator.SimLaunchHost-arm64"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    refused = probe.communicate(timeout=30)[0].decode().splitlines()
    assert probe.returncode == 0 and len(refused) == 3 and all(int(code) != 0 for code in refused), refused

    # the Watch app beside it (its own ContentView, a screen and a permission) isn't the phone app's
    found = anchors.extract(root, target=proj.variants[0].target)
    assert {(s["name"], s["file"]) for s in found["screens"]} == {("ContentView", "Tiny/TinyApp.swift"),
                                                                  ("AboutView", "Tiny/TinyApp.swift")}, found["screens"]
    assert {u["file"] for u in found["units"]} == {"Tiny/TinyApp.swift"}, found["units"]


def test_an_app_with_a_local_package_target_at_its_own_path_reads(tmp_path, monkeypatch):
    """Xcode refuses a local package whose target's own `path:` (outside Sources/) is missing: the mirror holds it."""
    monkeypatch.setattr(xcode, "_run", REAL[0])
    monkeypatch.setattr(xcode, "APPLICATIONS", REAL[1])
    root = tmp_path / "Tiny"
    shutil.copytree(TINY, root)
    (root / "Kit/Code/Foo").mkdir(parents=True)
    (root / "Kit/Code/Foo/Foo.swift").write_text("public let foo = 1\n")
    (root / "Kit/Package.swift").write_text(
        '// swift-tools-version:5.9\nimport PackageDescription\n\nlet package = Package(name: "Kit", '
        'platforms: [.iOS(.v17)], products: [.library(name: "Foo", targets: ["Foo"])], '
        'targets: [.target(name: "Foo", path: "Code/Foo")])\n')
    pbxproj = root / "Tiny.xcodeproj/project.pbxproj"
    text = pbxproj.read_text()
    for anchor, add in (
            ("/* Begin PBXNativeTarget section */", "/* Begin XCLocalSwiftPackageReference section */\n"
             "A10000000000000000000020 = {isa = XCLocalSwiftPackageReference; relativePath = Kit; };\n"
             "/* End XCLocalSwiftPackageReference section */\n/* Begin XCSwiftPackageProductDependency section */\n"
             "A10000000000000000000021 = {isa = XCSwiftPackageProductDependency; productName = Foo; };\n"
             "/* End XCSwiftPackageProductDependency section */\n"),
            ("productName = Tiny;", "packageProductDependencies = (A10000000000000000000021, );\n"),
            ("minimizedProjectReferenceProxies = 1;", "packageReferences = (A10000000000000000000020, );\n")):
        text = text.replace(anchor, add + anchor)
    pbxproj.write_text(text)

    p = project.read(root, root / "Tiny.xcodeproj")
    assert [(v.name, v.app_id) for v in p.variants] == [("Tiny", "dev.harmonify.tiny")]


def test_an_app_built_into_the_projects_own_folder_is_found(tmp_path, monkeypatch):
    """An app whose project sets its own products folder still builds in the box into harmonify's DerivedData."""
    assert USABLE, "HARMONIFY_REQUIRE_XCODE=1 needs Xcode 27 or later, opened once with its licence accepted"
    monkeypatch.setattr(xcode, "_run", REAL[0])
    monkeypatch.setattr(xcode, "APPLICATIONS", REAL[1])
    root = tmp_path / "Tiny"
    shutil.copytree(TINY, root)
    pbx = root / "Tiny.xcodeproj/project.pbxproj"
    text = pbx.read_text()
    for old, new in (
            ("/* Begin PBXFileReference section */", "/* Begin PBXBuildFile section */\n"
             "B1 = {isa = PBXBuildFile; productRef = B2; };\nK3 = {isa = PBXBuildFile; fileRef = K1; };\n"
             "/* End PBXBuildFile section */\n"
             "/* Begin PBXFileReference section */"),
            ("isa = PBXFrameworksBuildPhase; buildActionMask = 2147483647; files = ();",
             "isa = PBXFrameworksBuildPhase; buildActionMask = 2147483647; files = (B1, K3, );"),
            ("dependencies = ();", "dependencies = (K8, );"),
            ("children = (A10000000000000000000002 /* Tiny */, ", "children = (A10000000000000000000002, K2, "),
            ("children = (A10000000000000000000001 /* Tiny.app */, ", "children = (A10000000000000000000001, K1, "),
            ("targets = (A10000000000000000000006 /* Tiny */, A10000000000000000000012 /* TinyWatch */, );",
             "targets = (A10000000000000000000006, A10000000000000000000012, K6, );"),
            ("SWIFT_VERSION = 5.0; }; name = Debug;", "SWIFT_VERSION = 5.0; CONFIGURATION_BUILD_DIR = "
             '"$(PROJECT_DIR)/Products/$(CONFIGURATION)$(EFFECTIVE_PLATFORM_NAME)"; }; name = Debug;'),
            ("\t\t\tname = Tiny;\n", "\t\t\tname = Tiny;\n\t\t\tpackageProductDependencies = (B2, );\n"),
            ("\t\t\ttargets = (", "\t\t\tpackageReferences = (B3, );\n\t\t\ttargets = ("),
            ("/* Begin XCBuildConfiguration section */",
             "B3 = {isa = XCLocalSwiftPackageReference; relativePath = Greet; };\n"
             "B2 = {isa = XCSwiftPackageProductDependency; productName = Greet; };\n"
             "/* Begin XCBuildConfiguration section */"),
            ("/* Begin XCBuildConfiguration section */", KIT + "/* Begin XCBuildConfiguration section */")):
        assert old in text, old
        text = text.replace(old, new, 1)
    pbx.write_text(text)
    (root / "Greet/Sources/Greet").mkdir(parents=True)
    (root / "Greet/Package.swift").write_text(
        '// swift-tools-version:5.9\nimport PackageDescription\nlet package = Package(name: "Greet", platforms: '
        '[.iOS(.v17)], products: [.library(name: "Greet", targets: ["Greet"])], targets: [.target(name: "Greet")])\n')
    (root / "Greet/Sources/Greet/Greet.swift").write_text('public func greet() -> String { "hi" }\n')
    app_swift = root / "Tiny/TinyApp.swift"
    (root / "Kit").mkdir()
    (root / "Kit/Kit.swift").write_text('public func kit() -> String { "kit" }\n')
    app_swift.write_text("import Greet\nimport Kit\n" + app_swift.read_text().replace(
        'Text("A tiny app', 'Text(greet() + kit() + "A tiny app'))

    dd = tmp_path / "dd"
    argv, cwd = build.command(root / "Tiny.xcodeproj", "Tiny", dd)
    developer = xcode.installed().developer
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "USER")} | {"DEVELOPER_DIR": developer}
    (tmp_path / "home/tmp").mkdir(parents=True)
    dd.mkdir()
    policy = build.box_policy(root, dd, tmp_path / "home", developer, env, (), cwd)
    read = POPEN(policy, [argv[0], "-showBuildSettings", *argv[2:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                 stderr=subprocess.DEVNULL)  # as build.run asks, before the build
    try:
        settings = read.communicate(timeout=900)[0].decode("utf-8", "replace").splitlines()
    finally:  # a read stopped by the timeout never outlives the test
        if read.poll() is None:
            read.kill()
            read.wait()
    assert read.returncode == 0 and (moved := build._moved(settings, dd)) == ("Tiny",)
    p = POPEN(policy, build.command(root / "Tiny.xcodeproj", "Tiny", dd, moved)[0], stdin=subprocess.DEVNULL,
              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        out = p.communicate(timeout=900)[0].decode("utf-8", "replace")
    finally:  # a build stopped by the timeout never outlives the test
        if p.poll() is None:
            p.kill()
            p.wait()
    assert p.returncode == 0 and build.SUCCEEDED in out, out[-4000:]
    app = dd / build.PRODUCTS / "Tiny.app"
    assert plistlib.loads((app / "Info.plist").read_bytes())["CFBundleIdentifier"] == "dev.harmonify.tiny"
    assert (dd / build.PRODUCTS / "Kit.framework").is_dir() and not (root / "Products").exists()


def test_a_swift_package_with_a_macro_builds_in_the_box(tmp_path, monkeypatch):
    """A Swift package with a macro builds in the box, with Xcode's and Swift's own sandboxes turned off."""
    assert USABLE, "HARMONIFY_REQUIRE_XCODE=1 needs Xcode 27 or later, opened once with its licence accepted"
    monkeypatch.setattr(xcode, "_run", REAL[0])
    monkeypatch.setattr(xcode, "APPLICATIONS", REAL[1])
    root = tmp_path / "TinyPackage"
    shutil.copytree(TINY.parent / "TinyPackage", root)
    argv, cwd = build.command(root / "Package.swift", "TinyKit", tmp_path / "dd")
    developer = xcode.installed().developer
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "USER")} | {"DEVELOPER_DIR": developer}
    (tmp_path / "home/tmp").mkdir(parents=True)
    (tmp_path / "dd").mkdir()
    policy = build.box_policy(root, tmp_path / "dd", tmp_path / "home", developer, env, (), cwd)
    p = POPEN(policy, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=900)[0].decode("utf-8", "replace")
    assert p.returncode == 0 and build.SUCCEEDED in out, out[-4000:]


def test_a_metal_shader_builds_in_the_box_with_xcodes_downloaded_toolchain(tmp_path, monkeypatch):
    """A Metal shader builds in the box, which is handed Xcode's downloaded Metal toolchain, into default.metallib."""
    assert USABLE, "HARMONIFY_REQUIRE_XCODE=1 needs Xcode 27 or later, opened once with its licence accepted"
    monkeypatch.setattr(xcode, "_run", REAL[0])
    monkeypatch.setattr(xcode, "APPLICATIONS", REAL[1])
    developer = xcode.installed().developer
    if not xcode.downloaded_toolchains(developer):
        pytest.skip("no Metal toolchain installed (xcodebuild -downloadComponent MetalToolchain)")
    root = tmp_path / "Tiny"
    shutil.copytree(TINY, root)
    (root / "Tiny/Shaders.metal").write_text(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void doubler(device float *v [[buffer(0)]], uint i [[thread_position_in_grid]]) { v[i] *= 2.0; }\n",
        encoding="utf-8")
    argv, cwd = build.command(root / "Tiny.xcodeproj", "Tiny", tmp_path / "dd")
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "USER")} | {"DEVELOPER_DIR": developer}
    (tmp_path / "home/tmp").mkdir(parents=True)
    (tmp_path / "dd").mkdir()
    policy = build.box_policy(root, tmp_path / "dd", tmp_path / "home", developer, env, (), cwd)
    p = POPEN(policy, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=900)[0].decode("utf-8", "replace")
    assert p.returncode == 0 and build.SUCCEEDED in out, out[-4000:]
    assert (tmp_path / "dd" / build.PRODUCTS / "Tiny.app/default.metallib").stat().st_size > 0
