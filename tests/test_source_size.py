import os
import sys
import time
import timeit

import pytest

from harmonify.report import source_size

KT = 'val a = 1\n// c\n/* b\n c */\n\nval m = "image/*"\nval n = 2\n'
VALUES = '<resources><string name="a">A</string><string name="b">B</string><plurals name="p"/></resources>'
TRANSLATED = '<resources><string name="a">X</string></resources>'
CATALOG = """{
  "sourceLanguage" : "en",
  "strings" : {
    "hi" : {
      "localizations" : {
        "de" : {
          "stringUnit" : {
            "state" : "translated",
            "value" : "Hallo"
          }
        },
        "en" : {
          "stringUnit" : {
            "value" : "Hi"
          }
        }
      }
    }
  },
  "version" : "1.0"
}
"""  # as Xcode writes a String Catalog: 21 lines, 6 of them German


def _put(root, rel, data):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.write_bytes if isinstance(data, bytes) else path.write_text)(data)


def test_counts_every_bucket(tmp_path):
    src = tmp_path / "source"
    _put(src, "app/src/main/java/A.kt", KT)
    _put(src, "app/src/main/java/G.java", "// 中文注释\nclass G { String s = \"你好\"; }\n".encode("gbk"))
    _put(src, "core/testing/T.kt", "val t = 1\n")
    _put(src, "app/src/test/U.kt", "val u = 1\n")
    _put(src, "app/src/test/resources/fixture.json", '{\n"a": 1\n}\n')  # data, not code
    _put(src, "build-logic/convention/P.kt", "val p = 1\n")
    _put(src, "app/build.gradle.kts", "plugins {}\n")
    _put(src, "gradle.properties", "# a comment\nx=1\n")  # data, not code
    _put(src, "docs/x.md", "# x\n")
    _put(src, "assets/game.js", "a\nb\nc\n")
    _put(src, "libs/x.so", b"\x7fELF\x00\x00")
    _put(src, "_library/Ext/L.java", "class L {}\n")
    _put(src, "_library/Ext/src/test/LT.java", "class LT {}\n")
    _put(src, "settings.gradle", "include ':app'\n")
    _put(src, "_library/Ext/settings.gradle", "include ':ext'\n")  # its own build: still the library's source
    _put(src, "_library/Ext/assets/list.txt", "a\nb\n")  # a library's data, docs, translations, images: its part too
    _put(src, "_library/Ext/README.md", "# Ext\n")
    _put(src, "_library/Ext/res/values-ja/strings.xml", '<resources><string name="a">A</string></resources>\n')
    _put(src, "_library/Ext/logo.png", b"\x89PNG\x00")
    _put(src, "_library/Ext/res/drawable/l.png", b"\x89PNG\x00")  # never the app's assets, translations or images
    _put(src, "_library/Ext/assets/Loc.xcstrings", "{}\n")  # the library's, never an asset
    _put(src, "build/gen/B.kt", "val b = 1\n")
    res = "app/src/main/res/"
    _put(src, res + "values/strings.xml", VALUES)
    for q in ("de", "pt-rBR", "b+sr+Latn", "night", "v21"):
        _put(src, res + f"values-{q}/strings.xml", TRANSLATED)
    _put(src, res + "drawable-hdpi/i.png", b"\x89PNG\x00")
    _put(src, res + "drawable-xxhdpi/i.png", b"\x89PNG\x00")
    _put(src, res + "drawable/v.xml", "<vector/>\n")
    _put(src, res + "values/bad.xml", "<resources><string>")
    _put(src, "shared/src/commonMain/composeResources/values-fr/strings.xml", TRANSLATED)
    _put(src, "ios/AppTests/T.swift", "let t = 1\n")
    _put(src, "ios/AppUITests/U.swift", "let u = 1\n")
    _put(src, "ios/Pods/Lib/P.swift", "let p = 1\n")
    _put(src, "ios/Carthage/Checkouts/C.swift", "let c = 1\n")
    # byte 0xff on POSIX (os.fsdecode); a lone surrogate on Windows; APFS takes only UTF-8, so what they show as
    odd = "\ufffd" if sys.platform == "darwin" else "\udcff"
    _put(src, f"libs/odd{odd}.so", b"\x00")
    _put(src, f"odd.{odd}", "text\n")

    s = source_size.measure(src)

    kt = s.languages["Kotlin"]
    assert (kt.files, kt.code, kt.comment, kt.blank, kt.total) == (1, 3, 3, 1, 7)
    assert s.languages["Java"].files == 1 and s.languages["Java"].total == 2  # the library's source is its own part
    assert list(s.languages) == ["Kotlin", "Java", "Layout and resource XML"]  # no Swift: tests and vendored only
    assert (s.tests.files, s.build_scripts.files, s.docs.files) == (5, 4, 1)  # + settings.gradle
    assert (s.tests.code, s.build_scripts.code) == (4, 3)  # only programming-language files hold code
    ext = s.libraries["Ext"]  # all 9 files; code only in L.java, not its test or build script
    assert list(s.libraries) == ["Ext"] and (ext.files, ext.code, ext.nonblank) == (9, 1, 10)
    assert ".txt" not in s.other and ".png" not in s.other
    assert s.other[".js"].total == 3 and s.other[".\ufffd"].total == 1
    assert s.binary_files == 4 and s.binary_named == ["odd\ufffd.so", "x.so"]
    assert s.resources["Strings"] == 2 and s.resources["Plurals"] == 1
    assert s.resources["Translations besides the default"] == 4
    assert s.translations.files == 4  # a Compose Multiplatform translation counts like a res/ one
    assert s.other[".xml"].files == 2  # night and v21: not translations
    assert s.resources["Images"] == 1 and s.resources["Drawable XML files"] == 1  # i.png in two densities
    assert s.resources["Assets"] == 1
    assert "String arrays" not in s.resources
    assert s.unparsed_values == 1
    assert s.total.code == 3 + 1 + s.languages["Layout and resource XML"].code + 1  # A.kt, G.java, XML, L.java
    assert s.total.files == 1 + 1 + 3 + 9  # A.kt, G.java; strings.xml, bad.xml, v.xml; the library's 9


@pytest.mark.symlinks
def test_links_never_followed(tmp_path):
    src = tmp_path / "source"
    _put(src, "A.kt", "val a = 1\n")
    _put(src, "tests/T.kt", "val t = 1\n")
    os.symlink(src, src / "tests/fixtures", target_is_directory=True)
    os.symlink(src, src / "loop")
    os.symlink("/", src / "root")
    os.symlink(src / "A.kt", src / "B.kt")
    (src / "fastlane/metadata").mkdir(parents=True)
    os.symlink(src / "A.kt", src / "fastlane/metadata/description.txt")
    os.symlink(src, src / "fastlane/metadata/locale", target_is_directory=True)
    (src / "res").mkdir()
    os.symlink(src, src / "res/values-iw", target_is_directory=True)
    (src / "_library/Ext").mkdir(parents=True)
    os.symlink(src / "A.kt", src / "_library/Ext/l.kt")
    os.symlink(src, src / "_library/Lib", target_is_directory=True)  # a library's whole folder

    s = source_size.measure(src)

    assert s.languages["Kotlin"].files == 1
    assert s.tests.files == 1
    assert s.everything.nonblank == 11  # as ghloc.dev: a link is one line, whatever it points to
    assert {k: (v.files, v.nonblank) for k, v in s.libraries.items()} == {"Ext": (1, 1), "Lib": (1, 1)}
    assert s.store.nonblank == 2 and s.translations.nonblank == 1
    os.symlink(src, tmp_path / "linked")
    assert source_size.measure(tmp_path / "linked") == source_size.SourceSize()


def test_everything_counts_like_ghloc(tmp_path):
    """Everything counts like ghloc.dev: every non-blank line the AI can read, a binary as one line, output left out."""
    src = tmp_path / "source"
    _put(src, "app/src/main/java/A.kt", KT)  # 6: one blank line
    _put(src, "app/src/main/java/B.kt", b"val b = 1\r\n  \t\r\n\r\nval c = 2")  # 2: no newline at the end
    _put(src, "LICENSE", b"GPL\n\x0c\nterms\n")  # 1: a form feed makes it binary to ghloc
    _put(src, "libs/x.so", b"\x7fELF\x00\x00")  # 1
    _put(src, "app/src/test/T.kt", "val t = 1\n\n")  # 1
    _put(src, "app/build.gradle.kts", "plugins {}\n")  # 1
    _put(src, ".github/workflows/ci.yml", " " * 65537 + "on: push\njobs: {}\n")  # 2, first line crosses a chunk
    _put(src, ".github/asset", b"x" * 65537 + b"\x0c")  # 1, a binary file with a late control byte
    _put(src, ".github/res/layout/tool.xml", "<tool/>\n")  # 1, outside the app's resource breakdown
    _put(src, "build/info.txt", "build documentation\n")  # 1, authored files
    _put(src, "app/build/generated/A.kt", "val a = 0\n")
    _put(src, "app/.cxx/cache.txt", "generated\n")
    _put(src, "node_modules/pkg/index.js", "export const x = 1;\n")
    _put(src, "Pods/Library/fr.lproj/Localizable.strings", '"a" = "A";\n')
    _put(src, "Carthage/Build/Library.swift", "let a = 0\n")
    _put(src, "Carthage/Checkouts/Library.swift", "let a = 0\n")
    _put(src, "Carthage/README.md", "Dependency instructions\n")  # 1, authored files
    res = "app/src/main/res/"
    _put(src, res + "values/strings.xml", VALUES)  # 1
    _put(src, res + "values-de/strings.xml", TRANSLATED)  # a translation
    _put(src, res + "values-b+sr+Latn/strings.xml", TRANSLATED)  # a translation
    _put(src, res + "values-fil/strings.xml", TRANSLATED)  # a translation: a three-letter code
    _put(src, res + "values-car/strings.xml", TRANSLATED)  # 1: Android's car UI mode, not a language
    _put(src, res + "values-night/colors.xml", "<resources>\n</resources>\n")  # 2: not a language
    _put(src, "ios/App.xcodeproj/project.pbxproj", 'developmentRegion = "es-419";\n')  # 1
    _put(src, "ios/DerivedData/App/Library.swift", "let a = 0\n")
    _put(src, "ios/App/es-419.lproj/Localizable.strings", '"a" = "A";\n"b" = "B";\n')  # 2: development language
    _put(src, "ios/App/Base.lproj/Main.storyboard", "<document/>\n")  # 1
    _put(src, "ios/App/en.lproj/Localizable.strings", '"a" = "A";\n')  # a translation
    _put(src, "ios/App/en.lproj/Help/page.html", "<p>Help</p>\n")  # also a translation
    _put(src, "ios/App/mul.lproj/Main.xcstrings", "{}\n")  # 1: every language in one catalog
    _put(src, "ios/App/Localizable.xcstrings", CATALOG)  # 15: the source language's; "de" is a translation
    _put(src, "fastlane/Fastfile", "lane :beta do\nend\n")  # 2
    _put(src, "fastlane/metadata/android/en-US/full_description.txt", "A\n\nB\n")  # store texts
    _put(src, "fastlane/metadata/android/de/title.txt", "T\n")
    _put(src, "fastlane/metadata/android/en-US/images/icon.png", b"\x89PNG\x00")
    _put(src, "_library/Ext/L.java", "class L {}\n")  # 1

    s = source_size.measure(src)

    assert (s.everything.files, s.everything.nonblank) == (29, 60)  # 45 above, translations 11, the store 4
    assert s.binary_files == 2
    assert (s.translations.files, s.translations.nonblank) == (5, 11)
    assert (s.store.files, s.store.nonblank) == (3, 4)
    assert "Layouts" not in s.resources


@pytest.mark.parametrize(("layout", "kept", "translated"), [
    (('{"strings":{"hi":{"localizations":{'
      '"en":{"stringUnit":{"value":"Hi"}},'
      '"de":{"stringUnit":{"value":"Hallo"}}'
      '}}},"sourceLanguage":"en"}\n'), 1, 0),
    ('''{
  "strings": {
    "hi": {
      "localizations": {
        "en": {
          "stringUnit": {"value": "Hi"}
        },
        "de": {"stringUnit": {"value": "Hallo"}}
      }
    }
  },
  "sourceLanguage": "en"
}
''', 12, 1),
    (('{"sourceLanguage":"en","strings":{"hi":{"localizations":{"de":{\n'
      '"stringUnit":{"value":"Hallo"}\n'
      '},"en":{"stringUnit":{"value":"Hi"}}}}}}\n'), 2, 1),
])
def test_catalog_uses_its_original_lines(tmp_path, layout, kept, translated):
    _put(tmp_path, "Localizable.xcstrings", layout)
    size = source_size.measure(tmp_path)
    assert (size.other[".xcstrings"].nonblank, size.translations.nonblank) == (kept, translated)


def test_catalog_over_the_parse_limit_keeps_its_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(source_size, "MAX_XCSTRINGS", 64)
    _put(tmp_path, "Localizable.xcstrings", CATALOG)
    size = source_size.measure(tmp_path)
    assert (size.everything.nonblank, size.unparsed_catalogs) == (21, 1)


def test_catalog_that_cannot_be_opened_is_reported(tmp_path, monkeypatch):
    _put(tmp_path, "Localizable.xcstrings", CATALOG)
    _put(tmp_path, "_library/Locked/Loc.xcstrings", CATALOG)  # a library's: no empty library in the report either
    original_open = os.open

    def deny_catalog(path, *args, **kwargs):
        if os.fspath(path).endswith(".xcstrings"):
            raise PermissionError
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_catalog)
    size = source_size.measure(tmp_path)
    assert (size.everything.nonblank, size.unreadable_catalogs, size.libraries) == (0, 1, {})


@pytest.mark.posix
def test_unreadable_build_folder_preserves_the_rest_of_the_count(tmp_path):
    _put(tmp_path, "App.swift", "let a = 1\n")
    (tmp_path / "App.xcodeproj").mkdir()
    _put(tmp_path, "DerivedData/Generated.swift", "let b = 2\n" * 11)
    build = tmp_path / "build"
    build.mkdir(mode=0)
    try:
        assert source_size.measure(tmp_path).everything.nonblank == 1
    finally:
        build.chmod(0o700)


def test_swift_package_manifests_are_build_scripts(tmp_path):
    """Package.swift manifests, versioned ones too, are build scripts; Tuist's Project.swift may be source and stays code."""
    src = tmp_path / "source"
    manifest = '// swift-tools-version:5.9\nimport PackageDescription\nlet package = Package(name: "X")\n'
    for rel in ("Package.swift", "Package@swift-5.9.swift", "_library/Vendor/Package.swift"):
        _put(src, rel, manifest)
    _put(src, "Sources/App/A.swift", "let a = 1\n")
    _put(src, "_library/Vendor/Sources/V/V.swift", "let v = 1\n")
    _put(src, "Project.swift", "let p = 1\n")
    s = source_size.measure(src)
    assert s.total.code == 3  # A.swift, V.swift and Project.swift
    assert (s.build_scripts.files, s.build_scripts.code) == (2, 4)  # the app's two manifests, 2 lines of code each
    assert (s.libraries["Vendor"].files, s.libraries["Vendor"].code) == (2, 1)


def test_only_a_build_inside_a_build_is_build_scripts(tmp_path):
    src = tmp_path / "source"  # the project one folder down, nothing at the root
    _put(src, "proj/settings.gradle", "include ':app'\n")
    _put(src, "proj/app/A.kt", "val a = 1\n")
    _put(src, "proj/plugins/settings.gradle.kts", "\n")
    _put(src, "proj/plugins/src/P.kt", "val p = 1\n")

    s = source_size.measure(src)

    assert s.languages["Kotlin"].files == 1
    assert s.build_scripts.files == 3


def test_multi_line_literals_and_nested_comments():
    kotlin = (
        'val s = """\n'
        "/* not a comment\n"
        '"""\n'
        "/* a /* nested */ still comment */\n"
        "/* don't */ c = 'x'\n"
        "val z = 3\n"
    )
    java = (
        'String t = """\n'
        "    /* in a text block\n"
        '    """;\n'
        "/* a /* b */ int j = 1;\n"
        "int k = 2;\n"
    )
    kt = source_size.count_lines(kotlin, ".kt")
    assert (kt.code, kt.comment) == (5, 1)
    jv = source_size.count_lines(java, ".java")
    assert (jv.code, jv.comment) == (5, 0)


def test_crafted_lines_stay_fast(tmp_path):
    # a string that never closes, full of escaped quotes; a minified strings.xml whose every ' is escaped
    shapes = {
        "A.kt": ('val s = "', '\\"', 8_192, "\n"),
        "app/src/main/res/values/strings.xml": (
            "<resources>", '<string name="a">Don\\\'t /* x */</string>', 2_048, "</resources>"),
    }
    sizes = []
    for rel, (prefix, token, count, suffix) in shapes.items():
        roots = []
        for n in (count // 16, count):
            roots.append(tmp_path / rel.rsplit("/", 1)[-1] / str(n))
            _put(roots[-1], rel, prefix + token * n + suffix)
        # Compare equal total input: linear scans cost about the same, quadratic scans about 16 times more.
        # CPU time excludes time when a busy runner schedules other work.
        n_small, small = timeit.Timer(lambda: source_size.measure(roots[0]), timer=time.process_time).autorange()
        n_large, large = timeit.Timer(lambda: source_size.measure(roots[1]), timer=time.process_time).autorange()
        ratio = (large / n_large) / (16 * small / n_small)
        assert ratio < 4, (rel, ratio)
        sizes.append(source_size.measure(roots[1]))
    kt, xml = sizes
    assert kt.languages["Kotlin"].code == 1 and xml.resources["Strings"] == 2_048


def test_groovy_triple_single_quotes():
    gradle = "def s = '''\n// not a comment\n'''\n// comment\n"
    g = source_size.count_lines(gradle, ".gradle")
    assert (g.code, g.comment) == (3, 1)


def test_macos_copies_and_nul_code_files(tmp_path):
    src = tmp_path / "source"
    _put(src, "App/A.swift", "let a = 1\n")
    _put(src, "App/._A.swift", b"\x00\x05\x16\x07Mac OS X")
    _put(src, "__MACOSX/App/B.swift", "let b = 1\n")
    _put(src, "App/C.swift", b"let c = 1\x00\n")
    s = source_size.measure(src)
    assert s.languages["Swift"].files == 1 and s.binary_files == 1


def test_source_platform(tmp_path):
    assert source_size.measure(tmp_path / "none").platform == "Android"
    _put(tmp_path / "ios", "App.xcodeproj/project.pbxproj", "{}\n")
    _put(tmp_path / "ios", "App/A.swift", "let a = 1\n")
    assert source_size.measure(tmp_path / "ios").platform == "iOS"
    _put(tmp_path / "spm", "Package.swift", "// swift-tools-version:5.9\n")
    assert source_size.measure(tmp_path / "spm").platform == "iOS"
    _put(tmp_path / "both", "iosApp/iosApp.xcworkspace/contents.xcworkspacedata", "<x/>\n")
    _put(tmp_path / "both", "androidApp/src/main/AndroidManifest.xml", "<manifest/>\n")
    assert source_size.measure(tmp_path / "both").platform == "Android"


def test_library_with_its_own_build_counts_at_any_depth(tmp_path):
    """A library with its own settings.gradle at any depth is all the library's, its tests and included builds too."""
    src = tmp_path / "source"
    _put(src, "settings.gradle", "include ':app'\n")
    _put(src, "app/src/main/java/A.kt", "val a = 1\n")
    lib = "_library/Ext/Ext-master/"
    _put(src, lib + "settings.gradle.kts", "include(\":lib\")\n")
    _put(src, lib + "lib/src/main/java/L.java", "class L {}\n")
    _put(src, lib + "lib/src/test/T.java", "class T {}\n")
    _put(src, lib + "conv/settings.gradle", "\n")
    _put(src, lib + "conv/P.kt", "val p = 1\n")
    _put(src, lib + "lib/src/main/res/values/strings.xml", '<resources><string name="a">A</string></resources>\n')
    s = source_size.measure(src)
    ext = s.libraries["Ext"]
    assert (ext.files, ext.code) == (6, 2) and "Java" not in s.languages  # L.java and strings.xml, a part of its own
    assert s.total.code == 3  # the headline: A.kt and the library's code, not its test or build scripts
    assert s.resources == {}  # its strings are its own, not the app's
    assert (s.tests.files, s.build_scripts.files, s.languages["Kotlin"].files) == (0, 1, 1)  # the app's: A.kt
