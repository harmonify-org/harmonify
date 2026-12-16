"""What an Android build needs: from the project's files, and from a failed build's own words."""

from harmonify.android import needs

WRAPPER = "distributionUrl=https\\://services.gradle.org/distributions/gradle-{v}-bin.zip\n"


def _project(root, files):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_reads_catalog_sdk_native_parts_and_toolchains(tmp_path):
    """Reads catalog and root `ext` parts, NDK and CMake only with native code, the toolchain's Java and Gradle's."""
    root = _project(tmp_path, {
        "gradle/wrapper/gradle-wrapper.properties": WRAPPER.format(v="7.2"),
        "gradle/libs.versions.toml": '[versions]\ncompile-sdk = "34"\n',
        "build.gradle": "ext {\n    buildTools = '34.0.0'\n}\n",
        "settings.gradle": "include ':app', ':lib'\n",
        "app/build.gradle": "android {\n  compileSdk libs.versions.compile.sdk.get().toInteger()\n"
                            "  buildToolsVersion rootProject.ext.buildTools\n  ndkVersion '25.2.9519653'\n"
                            "  externalNativeBuild { cmake { version '3.22.1'\n path 'CMakeLists.txt' } }\n}\n"
                            "kotlin { jvmToolchain(11) }\n",
        "lib/build.gradle": "android { compileSdkVersion 33\n ndkVersion '21.4.7075529' }\n",  # no native code
    })
    n = needs.read(root)
    assert n.java == 11 and n.toolchains == {11}
    assert n.packages == {"platforms;android-34", "build-tools;34.0.0", "ndk;25.2.9519653", "cmake;3.22.1",
                          "platforms;android-33"}


def test_agp9_block_and_convention_plugin_catalog(tmp_path):
    """AGP 9's `compileSdk { version = release(36) }`, and a convention plugin's SDK read from the catalog."""
    a = _project(tmp_path / "a", {"gradle/wrapper/gradle-wrapper.properties": WRAPPER.format(v="9.4.1"),
                                  "settings.gradle.kts": 'include(":app")\n',
                                  "app/build.gradle.kts": "android {\n compileSdk {\n  version = release(36)\n }\n}\n"})
    b = _project(tmp_path / "b", {"gradle/wrapper/gradle-wrapper.properties": WRAPPER.format(v="8.7"),
                                  "gradle/libs.versions.toml": '[versions]\ncompileSdk = "35"\n',
                                  "settings.gradle.kts": 'include(":app")\n',
                                  "app/build.gradle.kts": 'plugins { id("my.android.application") }\n'})
    assert needs.read(a).packages == {"platforms;android-36"} and needs.read(a).java == 17
    assert needs.read(b).packages == {"platforms;android-35"}
    (b / needs.DAEMON_JVM).write_text("toolchainVendor=JETBRAINS\ntoolchainVersion=21\n")  # Gradle runs on it
    assert needs.read(b).java == 21


def test_api_37_on_names_the_platform_with_its_minor_level(tmp_path):
    """From API 37 the platform is named with its minor level (android-37.0), as AGP asks; `minorApiLevel` picks one."""
    cases = {"compileSdk = 37": "platforms;android-37.0", "compileSdk = 36": "platforms;android-36",
             "compileSdk {\n  version = release(37) { minorApiLevel = 2 }\n }": "platforms;android-37.2",
             "compileSdk {\n  version = release(36) {\n   minorApiLevel = 1\n  }\n }": "platforms;android-36.1",
             "compileSdk {\n  version = release(37)\n }": "platforms;android-37.0",
             'compileSdkVersion "android-37"': "platforms;android-37.0",
             'compileSdkVersion "android-36.0"': "platforms;android-36",
             "compileSdk = 36\n compileSdkMinor = 1": "platforms;android-36.1",
             "compileSdk {\n  version = release(37) { minorApiLevel.set(1) }\n }": "platforms;android-37.1",
             "compileSdk {\n  version = release(36).apply { minorApiLevel = 1 }\n }": "platforms;android-36.1"}
    for i, (line, want) in enumerate(cases.items()):
        root = _project(tmp_path / str(i), {"settings.gradle.kts": 'include(":app")\n',
                                            "app/build.gradle.kts": f"android {{\n {line}\n}}\n"})
        assert needs.read(root).packages == {want}, line
    catalog = _project(tmp_path / "c", {"gradle/libs.versions.toml": '[versions]\ncompileSdk = "37"\n',
                                        "settings.gradle.kts": 'include(":app")\n',
                                        "app/build.gradle.kts": 'plugins { id("my.android.application") }\n'})
    assert needs.read(catalog).packages == {"platforms;android-37.0"}


def test_failure_words_name_the_missing_parts():
    """AGP's and Gradle's own words for a missing part, Java or toolchain; any other failure names nothing."""
    out = ("> Failed to find Build Tools revision 36.0.0\n"  # Gradle's own words (AGP 9.1)
           "> Failed to find target with hash string 'android-36' in: /sdk\n"
           "> No version of NDK matched the requested version 26.1.10909125. Versions available locally: 25.1.8937393\n"
           "> CMake '3.22.1' was not found in SDK, PATH, or by cmake.dir property.\n")
    assert needs.from_failure(out) == ["platforms;android-36", "build-tools;36.0.0",
                                       "ndk;26.1.10909125", "cmake;3.22.1"]
    # AGP can ask for android-36.0; Google names that platforms;android-36, and only 37 on with a minor
    assert needs.from_failure("Failed to find target with hash string 'android-36.0' in: /sdk") == ["platforms;android-36"]
    assert needs.from_failure("Failed to find Platform SDK with path: platforms;android-36.0") == ["platforms;android-36"]
    assert needs.from_failure("Failed to find target with hash string 'android-37.0' in: /sdk") == ["platforms;android-37.0"]
    assert needs.from_failure("Failed to find target with hash string 'android-36-ext19' in: /sdk") == [
        "platforms;android-36-ext19"]
    assert needs.java_from_failure("Android Gradle plugin requires Java 17 to run. You are currently using Java 11.") == 17
    # javac on Gradle's own Java, older than the source level the project sets (recorded from an F-Droid app's build,
    # Gradle 9.6.1 on Java 17): the build runs on that Java instead
    assert needs.java_from_failure("> Java compilation initialization error\n    error: invalid source release: 21") == 21
    assert needs.java_from_failure("error: release version 21 not supported") == 21
    assert needs.java_from_failure("error: invalid target release: 1.8") == 8
    assert needs.java_from_failure("> Dependency requires at least JVM runtime version 21. This build uses a Java 17 JVM.") == 21
    assert needs.java_from_failure("class file has wrong version 65.0, should be 61.0") == 21  # 65: Java 21
    from pathlib import Path
    from harmonify.android import build
    tools = build.Tools(Path("d"), Path("j"), (), Path("s"), "harmonify", 21)  # only ever a newer Java than this one
    for text, java in (("error: release version 7 not supported", None), ("error: invalid source release: 25", 25)):
        step = build._Step(None, None, None, None, {})
        assert build._more_parts(step, build.Result(False, "parts", text=text), tools) is (java is not None)
        assert step.java == java
    assert needs.toolchains_from_failure("No matching toolchains found for requested specification: "
                                         "{languageVersion=21, vendor=any, implementation=vendor-specific}") == {21}
    assert needs.toolchains_from_failure(  # Gradle 9.4.1's own words
        "Cannot find a Java installation on your machine (Linux 6.8.0 amd64) matching: {languageVersion=21, "
        "vendor=JetBrains, implementation=vendor-specific, nativeImageCapable=false}. Toolchain auto-provisioning is "
        "not enabled.") == {21}
    unrelated = "e: file:///x/Main.kt:3:5 Unresolved reference: foo\n> Compilation error. See log for more details"
    assert needs.from_failure(unrelated) == [] and needs.java_from_failure(unrelated) is None
