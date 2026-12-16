import json
import os
import zipfile

import pytest

from harmonify.migration import source_platform
from harmonify.migration.layout import Migration
from harmonify.system import host
from test_project import android, key, write
from conftest import REAL_NATIVE_CPU


def test_android_only(tmp_path):
    root = android(tmp_path / "App")
    assert source_platform.found(root) == {"android": root}


def test_nothing_found(tmp_path):
    (tmp_path / "Empty").mkdir()
    assert source_platform.found(tmp_path / "Empty") == {}


def test_ios_xcodeproj_at_path(tmp_path):
    root = write(tmp_path / "Weather", {"Weather.xcodeproj/project.pbxproj": "{}\n"})
    assert source_platform.found(root) == {"ios": root / "Weather.xcodeproj"}


def test_ios_one_level_below(tmp_path):
    write(tmp_path / "Weather", {"ios/Weather.xcodeproj/project.pbxproj": "{}\n", "README.md": "x\n"})
    assert source_platform.found(tmp_path / "Weather") == {"ios": tmp_path / "Weather/ios/Weather.xcodeproj"}


def test_gradle_project_without_an_app_holding_an_ios_sample(tmp_path, monkeypatch):
    """A Gradle library holding an iOS sample is its Android project off an iOS-capable Mac, and an iOS app on one."""
    root = write(tmp_path / "Lib", {"settings.gradle": "include ':lib'\n",
                                    "lib/build.gradle": "apply plugin: 'com.android.library'\n",
                                    "sample-ios/S.xcodeproj/project.pbxproj": "{}\n"})
    monkeypatch.setattr(source_platform, "ios_host", lambda: False)
    assert key(lambda: source_platform.found(root)) == ("migrate.no_app_module", {"path": root})
    app = write(root / "apps/Weather", {"ios/W.xcodeproj/project.pbxproj": "{}\n"})  # under one far above: iOS
    assert source_platform.found(app) == {"ios": app / "ios/W.xcodeproj"}
    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    assert source_platform.found(root) == {"ios": root / "sample-ios/S.xcodeproj"}
    assert source_platform.found(root / "sample-ios") == {"ios": root / "sample-ios/S.xcodeproj"}


def test_swift_package(tmp_path):
    root = write(tmp_path / "Pkg", {"Package.swift": "// swift-tools-version:5.9\n"})
    assert source_platform.found(root) == {"ios": root / "Package.swift"}


@pytest.mark.parametrize("name, text", [
    ("App.xcodeproj", 'productType = "com.apple.product-type.framework";'),
    ("Package.swift", 'let products = [.library(name: "SDK", targets: ["SDK"])]'),
])
@pytest.mark.parametrize("state", ["missing", "folder", "too-large", "growing",
                                   pytest.param("linked", marks=pytest.mark.symlinks),
                                   pytest.param("pipe", marks=pytest.mark.posix)])
def test_unavailable_ios_products_stay_unknown(tmp_path, monkeypatch, name, text, state):
    marker = tmp_path / name
    source = marker / "project.pbxproj" if marker.suffix == ".xcodeproj" else marker
    source.parent.mkdir(parents=True, exist_ok=True)
    if state == "folder":
        source.mkdir()
    elif state == "linked":
        target = tmp_path / "library"
        target.write_text(text)
        source.symlink_to(target)
    elif state == "pipe":
        os.mkfifo(source)
    elif state != "missing":
        source.write_text(text)

        def grow():
            with source.open("ab") as f:
                f.truncate(16 * 1024 * 1024 + 1)

        if state == "too-large":
            grow()
        elif state == "growing":
            fstat = os.fstat

            def grown(fd):
                before = fstat(fd)
                grow()
                return before

            monkeypatch.setattr(os, "fstat", grown)
    assert not source_platform.builds_no_app(marker)
    if state == "linked" and marker.suffix == ".xcodeproj":
        source.unlink()
        source.write_text(text)
        target = tmp_path / "Library.xcodeproj"
        marker.rename(target)
        marker.symlink_to(target, target_is_directory=True)
        assert not source_platform.builds_no_app(marker)


def test_workspace_preferred_over_project(tmp_path):
    root = write(tmp_path / "App", {"App.xcodeproj/project.pbxproj": "{}\n",
                                    "App.xcworkspace/contents.xcworkspacedata": "<x/>\n"})
    assert source_platform.found(root) == {"ios": root / "App.xcworkspace"}


def test_workspace_inside_xcodeproj_ignored(tmp_path):
    root = write(tmp_path / "App", {"App.xcodeproj/project.xcworkspace/contents.xcworkspacedata": "<x/>\n"})
    assert source_platform.found(root) == {"ios": root / "App.xcodeproj"}


@pytest.mark.parametrize("folder", ["android", "android/MyApp"])
def test_both_android_and_ios(tmp_path, folder):
    """Also the Android app two folders down beside ios/; alone it is no project there."""
    android(tmp_path / "Weather" / folder)
    write(tmp_path / "Weather", {"ios/Weather.xcodeproj/project.pbxproj": "{}\n"})
    assert source_platform.found(tmp_path / "Weather") == {"android": tmp_path / "Weather" / folder,
                                                           "ios": tmp_path / "Weather/ios/Weather.xcodeproj"}


def test_several_android_projects_found_apart_are_refused_beside_an_ios_app(tmp_path):
    """The search two folders down refuses several Android projects found apart, never calling it no project."""
    repo = write(tmp_path / "Repo", {"ios/App.xcodeproj/project.pbxproj": "{}\n"})
    for name in ("android/A", "android/B", "other/C"):
        android(repo / name)
    assert key(lambda: source_platform.found(repo))[0] == "migrate.several_projects"
    two = write(tmp_path / "Two", {"ios/App.xcodeproj/project.pbxproj": "{}\n"})  # two folders down, apart
    android(two / "x/a")
    android(two / "y/b")
    assert key(lambda: source_platform.found(two)) == ("migrate.several_projects", {"path": two, "names": "x/a, y/b"})


def test_kmp_is_both(tmp_path):
    root = android(tmp_path / "Kmp", **{"iosApp/iosApp.xcodeproj/project.pbxproj": "{}\n"})
    assert source_platform.found(root) == {"android": root, "ios": root / "iosApp/iosApp.xcodeproj"}


def test_pods_and_hidden_folders_not_an_app(tmp_path):
    root = write(tmp_path / "App", {"Pods/Pods.xcodeproj/project.pbxproj": "{}\n",
                                    ".build/checkouts/Package.swift": "//\n"})
    assert source_platform.found(root) == {}


def test_zip_never_looks_above(tmp_path):
    android(tmp_path / "Outer")
    inner = write(tmp_path / "Outer/unpacked", {"ios/App.xcodeproj/project.pbxproj": "{}\n"})
    assert source_platform.found(inner, upward=False) == {"ios": inner / "ios/App.xcodeproj"}


def test_two_ios_apps_refused(tmp_path):
    root = write(tmp_path / "Apps", {"a/A.xcodeproj/project.pbxproj": "{}\n", "b/B.xcodeproj/project.pbxproj": "{}\n"})
    assert key(lambda: source_platform.found(root)) == ("migrate.several_ios", {"path": root, "names": "a, b"})


@pytest.mark.parametrize("os_name, cpu, ok", [("darwin", "1", True), ("darwin", "", False), ("linux", "1", False),
                                              ("win32", "1", False)])
def test_ios_host(monkeypatch, os_name, cpu, ok):
    monkeypatch.setattr("sys.platform", os_name)
    monkeypatch.setattr(host, "_run", lambda *a: cpu)
    monkeypatch.setattr(host, "cpu", lambda: "x86_64")
    monkeypatch.setattr(host, "native_cpu", REAL_NATIVE_CPU)  # the reading itself, even where conftest fakes x64
    host.native_cpu.cache_clear()
    try:
        assert source_platform.ios_host() is ok
    finally:
        host.native_cpu.cache_clear()


def test_recorded(tmp_path):
    m = Migration(tmp_path / "M")
    m.records.mkdir(parents=True)
    assert source_platform.recorded(m) is None  # no record, or one made before the field
    m.record_file.write_text(json.dumps({"format": 1}))
    assert source_platform.recorded(m) is None
    m.record_file.write_text(json.dumps({"format": 1, "source_platform": "ios"}))
    assert source_platform.recorded(m) == "ios"


def test_recorded_reads_only_a_record(tmp_path):
    """Read as layout.open reads it: one harmonify didn't write (no whole-number format) or can't read is None."""
    m = Migration(tmp_path / "M")
    m.records.mkdir(parents=True)
    m.record_file.write_text(json.dumps({"source_platform": "ios"}))
    assert source_platform.recorded(m) is None
    m.record_file.write_text("{not json")
    assert source_platform.recorded(m) is None


def test_android_with_several_xcode_projects_takes_android(tmp_path):
    """Samples or a Flutter app's ios/ and macos/ beside an Android app: never a refusal the Android app didn't have."""
    root = android(tmp_path / "Sdk", **{"sample-ios/A.xcodeproj/project.pbxproj": "{}\n",
                                        "sample-mac/B.xcodeproj/project.pbxproj": "{}\n"})
    assert source_platform.found(root) == {"android": root}


@pytest.mark.parametrize("files, ios_only", [
    ({"App/App.xcodeproj/project.pbxproj": "{}"}, True),
    ({"App/App.xcodeproj/project.pbxproj": "{}", "App/settings.gradle": ""}, False),
    ({"ios/App.xcodeproj/project.pbxproj": "{}", "build/settings.gradle": "", "build/app/build.gradle": ""}, False),
    ({"ios/App.xcodeproj/project.pbxproj": "{}", "App/Settings.gradle": "", "App/app/Build.gradle": ""}, False),
    ({"App/Pods/Pods.xcodeproj/project.pbxproj": "{}"}, False),
    ({"lib/settings.gradle.kts": ""}, False),
    ({"W/ios/W.xcodeproj/project.pbxproj": "{}", "W\\android\\settings.gradle": "", "W\\android\\app\\build.gradle": ""}, False),
])
def test_zip_ios_only_never_takes_a_gradle_file_for_none(tmp_path, files, ios_only):
    """Only a zip with no Gradle file anywhere is iOS-only; one that may hold an Android app is left to the unpack."""
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    assert source_platform.zip_ios_only(path) is ios_only
