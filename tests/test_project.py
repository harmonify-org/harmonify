import time
from pathlib import Path

import pytest

from harmonify import config
from harmonify.android import project
from harmonify.android.project import Variant

APP = 'plugins {\n    id("com.android.application")\n}\n'
MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:label="@string/n">
<activity android:name=".Main"><intent-filter><action android:name="android.intent.action.MAIN"/>
<category android:name="android.intent.category.LAUNCHER"/></intent-filter></activity></application></manifest>"""


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def android(root, app_script=APP, settings='include(":app")\n', **more):
    return write(root, {"settings.gradle.kts": settings, "app/build.gradle.kts": app_script,
                        "app/src/main/AndroidManifest.xml": MANIFEST, **more})


def key(call):
    with pytest.raises(config.ConfigError) as e:
        call()
    return e.value.key, dict(e.value.params)


def test_input_matrix(tmp_path):
    """Each wrong answer either refuses a real app or migrates a kind harmonify refuses."""
    root = android(tmp_path / "Cool", **{"app/src/main/res/values/strings.xml":
                                         '<resources><string name="n">Cool Mall</string></resources>',
                                         "build-logic/settings.gradle.kts": "",
                                         "build-logic/convention/build.gradle.kts": "plugins { `kotlin-dsl` }",
                                         "build.gradle.kts": 'plugins {\n    alias(libs.plugins.android.application)'
                                                             '.apply(false)\n    id("com.android.application") '
                                                             'version "8.4.0" apply false\n}\n'})
    assert project.find_root(root / "app/src/main") == root
    assert project.find_root(root / "build-logic/convention") == root  # its own settings file, no app module
    read = project.read(root)
    assert (read.label, [v.module for v in read.variants]) == ("Cool Mall", [":app"])  # never the root's apply false

    two = tmp_path / "samples"
    android(two / "A")
    android(two / "B")
    assert key(lambda: project.find_root(two)) == ("migrate.several_projects", {"path": two, "names": "A, B"})
    (two / "B/settings.gradle.kts").unlink()
    (two / "B/app/build.gradle.kts").unlink()
    assert project.find_root(two) == two / "A"

    flutter = android(tmp_path / "f/android", **{"../pubspec.yaml": "name: x\ndependencies:\n  flutter:\n    sdk: flutter\n"})
    assert project.refused(project.find_root(flutter)) == ("migrate.flutter", "")
    rn = android(tmp_path / "rn", **{"package.json": '{"dependencies": {"react-native": "0.74.0"}}'})
    assert project.refused(rn) == ("migrate.react_native", "")

    cmp_ = android(tmp_path / "cmp", settings='include(":app")\ninclude(":composeApp")\n', **{
        "gradle/libs.versions.toml": '[plugins]\ncompose-mp = { id = "org.jetbrains.compose", version = "1.7.0" }\n',
        "composeApp/build.gradle.kts": "plugins {\n    alias(libs.plugins.compose.mp)\n}\n",
        "composeApp/src/commonMain/kotlin/App.kt": "", "app/src/main/kotlin/Main.kt": ""})
    assert project.refused(cmp_) == ("migrate.compose_mp", ":composeApp")
    kmp = android(tmp_path / "kmp", settings='include(":app", ":shared")\n', **{
        "shared/build.gradle.kts": 'plugins { kotlin("multiplatform") }\n', "shared/src/commonMain/kotlin/A.kt": ""})
    assert project.refused(kmp) is None and [v.module for v in project.read(kmp).variants] == [":app"]

    # a watch, TV or car app beside the phone app (Pocket Casts, Home Assistant): read, and offered grey; a phone app
    # may take a TV too (leanback not required), and a watch feature in a comment is none
    def feature(name, required=None):
        attr = "" if required is None else f'\n        android:required="{required}"'
        return MANIFEST.replace("<application", f'<uses-feature\n        android:name="{name}"{attr} />\n<application')

    def offers(root):
        return [(v.module, v.name, v.offer) for v in project.read(root).variants]

    devices = android(tmp_path / "devices", settings='include(":wear", ":app", ":tv", ":automotive")\n', **{
        "app/src/main/AndroidManifest.xml": feature("android.software.leanback", "false").replace(
            "<application", '<!-- <uses-feature android:name="android.hardware.type.watch"/> --><application').replace(
            '"@string/n"', '"Phone"'),
        "wear/build.gradle.kts": APP,
        "wear/src/main/AndroidManifest.xml": feature("android.hardware.type.watch").replace('"@string/n"', '"Watch"'),
        "tv/build.gradle.kts": APP, "tv/src/main/AndroidManifest.xml": feature("android.software.leanback", "true"),
        "automotive/build.gradle.kts": APP,
        "automotive/src/main/AndroidManifest.xml": feature("android.hardware.type.automotive", "true")})
    assert offers(devices) == [(":wear", "debug", "grey"), (":app", "debug", "pick"), (":tv", "debug", "grey"),
                               (":automotive", "debug", "grey")]
    assert project.read(devices).label == "Phone"  # the phone app's, not the first module's
    tv_only = MANIFEST.replace("category.LAUNCHER", "category.LEANBACK_LAUNCHER")  # Jetcaster's tv: TV's launcher only
    both = MANIFEST.replace("</intent-filter>", '</intent-filter><intent-filter><action android:name="android.intent.'
                            'action.MAIN"/><category android:name="android.intent.category.LEANBACK_LAUNCHER"/>'
                            "</intent-filter>")  # NewPipe, Home Assistant :app: a phone app the TV opens too
    jetcaster = android(tmp_path / "jetcaster", settings='include(":app", ":tv", ":both")\n', **{
        "tv/build.gradle.kts": APP, "tv/src/main/AndroidManifest.xml": tv_only.replace(
            "<application", '<uses-feature android:name="android.software.leanback" android:required="false"/><application'),
        "both/build.gradle.kts": APP, "both/src/main/AndroidManifest.xml": both})
    assert offers(jetcaster) == [(":app", "debug", "pick"), (":both", "debug", "pick"), (":tv", "debug", "grey")]
    removed = MANIFEST.replace("<application", '<uses-feature tools:node="remove" android:name="android.hardware.type.watch"/>'
                                               '<application')  # a library's watch feature taken out: a phone app
    shared = write(tmp_path / "devices2", {"app/src/main/AndroidManifest.xml": removed,
                                           "phone/src/main/AndroidManifest.xml": MANIFEST, "phone/build.gradle.kts": APP,
                                           "settings.gradle.kts": 'include(":app", ":phone")\n', "app/build.gradle.kts": APP})
    assert offers(shared) == [(":app", "debug", "pick"), (":phone", "debug", "pick")]
    watch = android(tmp_path / "watch", **{"app/src/main/AndroidManifest.xml": feature("android.hardware.type.watch")})
    assert offers(watch) == [(":app", "debug", "grey")]
    # a flavor's manifest is that flavor's alone: a tv flavor requiring a TV leaves the phone flavor a phone app. As
    # Android's merger has it, any declaration requiring it wins (a later required="false" doesn't), and a later
    # source set's tools:node="remove" or "replace" takes the earlier ones out, in Gradle's order: main, the flavors
    # (the first dimension's last), their combination, debug, the variant
    flavored = APP + 'android { flavorDimensions += listOf("device", "tier")\nproductFlavors {\n' \
                     'create("phone") { dimension = "device" }\ncreate("tv") { dimension = "device" }\n' \
                     'create("free") { dimension = "tier" } } }\n'
    remove = MANIFEST.replace("<application", '<uses-feature tools:node="remove" android:name="android.software.leanback"/>'
                                               '<application')
    replace = feature("android.software.leanback", "false").replace("<uses-feature", '<uses-feature tools:node="replace"')
    tv_flavor = android(tmp_path / "tvflavor", app_script=flavored, **{
        "app/src/tv/AndroidManifest.xml": feature("android.software.leanback")})

    def tv(**sets):
        for name in ("free", "tvFree", "debug", "tvFreeDebug"):
            (tv_flavor / f"app/src/{name}/AndroidManifest.xml").unlink(missing_ok=True)
        for name, text in sets.items():
            (tv_flavor / f"app/src/{name}").mkdir(exist_ok=True)
            (tv_flavor / f"app/src/{name}/AndroidManifest.xml").write_text(text)
        return dict((n, o) for _, n, o in offers(tv_flavor))

    assert tv() == {"phoneFreeDebug": "pick", "tvFreeDebug": "grey"}
    assert tv(debug=feature("android.software.leanback", "false"))["tvFreeDebug"] == "grey"  # any true wins
    assert tv(free=remove)["tvFreeDebug"] == "grey"  # the tier flavor ranks below the device flavor
    assert tv(tvFree=remove)["tvFreeDebug"] == "pick"  # their combination ranks above both
    assert tv(debug=replace)["tvFreeDebug"] == "pick"
    assert tv(debug=feature("android.software.leanback", "false").replace(
        "<uses-feature", '<uses-feature tools:replace="android:required"'))["tvFreeDebug"] == "pick"
    assert tv(debug=feature("android.software.leanback"), tvFreeDebug=remove)["tvFreeDebug"] == "pick"  # the variant: last
    for i, hostile in enumerate(["<!--" * 40_000, "<uses-feature " * 70_000]):  # nothing closed: read once (14 s for
        start = time.monotonic()  # 128 KiB of comment openings when rescanned from each)
        project.read(android(tmp_path / f"hostile{i}", **{"app/src/main/AndroidManifest.xml": hostile}))
        assert time.monotonic() - start < 2, hostile[:13]

    # a convention plugin applies com.android.application: an applicationId, or the project's own build logic
    conv = android(tmp_path / "conv", app_script='plugins { alias(libs.plugins.nia.android.application) }\n'
                   'android { defaultConfig { applicationId = "com.x.conv" } }\n')
    assert [(v.module, v.app_id, v.debug_suffix) for v in project.read(conv).variants] == [(":app", "com.x.conv", None)]
    logic = android(tmp_path / "logic", app_script='plugins { alias(libs.plugins.cm.app.compose) }\n', **{
        "settings.gradle.kts": 'pluginManagement { includeBuild("build-logic") }\ninclude(":app")\n',
        "gradle/libs.versions.toml": '[plugins]\ncm-app-compose = { id = "cm.app.compose" }\n',
        "build-logic/convention/build.gradle.kts": 'gradlePlugin { plugins {\n'
        '  register("a") { id = "cm.app"; implementationClass = "AppPlugin" }\n'
        '  register("c") { id = "cm.app.compose"; implementationClass = "AppComposePlugin" }\n} }\n',
        "build-logic/convention/src/main/kotlin/AppPlugin.kt": 'apply("com.android.application")',
        "build-logic/convention/src/main/kotlin/AppComposePlugin.kt": 'pluginManager.apply("cm.app")'})
    assert [v.module for v in project.read(logic).variants] == [":app"]
    # home-assistant/android: its build logic's own helper, `fun Provider<PluginDependency>.getPluginId()`
    helper = android(tmp_path / "helper", app_script='plugins { alias(libs.plugins.ha.app) }\n', **{
        "settings.gradle.kts": 'pluginManagement { includeBuild("build-logic") }\ninclude(":app")\n',
        "gradle/libs.versions.toml": '[plugins]\nha-app = { id = "ha.app" }\n'
                                     'android-application = { id = "com.android.application" }\n',
        "build-logic/convention/build.gradle.kts": 'gradlePlugin { plugins { register("a") {\n'
        '  id = libs.plugins.ha.app.get().pluginId\n  implementationClass = "AppPlugin" } } }\n',
        "build-logic/convention/src/main/kotlin/AppPlugin.kt":
        'with(target) { apply(plugin = libs.plugins.android.application.getPluginId()) }'})
    assert [v.module for v in project.read(helper).variants] == [":app"]


def test_app_ids_and_variants(tmp_path):
    flavors = android(tmp_path / "fl", app_script=APP + """android {
    namespace = "base.ns"
    defaultConfig { applicationId = "base" }
    flavorDimensions += listOf("tier", "store")
    productFlavors {
        create("paid") { dimension = "tier" }
        create("free") { dimension = "tier"; applicationIdSuffix = ".free" }
        create("play") { dimension = "store" }
        create("fdroid") { dimension = "store" }
    }
    buildTypes { debug { applicationIdSuffix = ".debug" } }
}
""")
    got = [(v.name, v.app_id, v.debug_suffix) for v in project.read(flavors).variants]
    assert got == [("freeFdroidDebug", "base.free", ".debug"), ("freePlayDebug", "base.free", ".debug"),
                   ("paidFdroidDebug", "base", ".debug"), ("paidPlayDebug", "base", ".debug")]

    groovy = android(tmp_path / "gr", settings="include ':app'\n", app_script="""apply plugin: 'com.android.application'
android { defaultConfig { applicationId rootProject.ext.appId } }
""")
    assert [v.app_id for v in project.read(groovy).variants] == [None]  # never the namespace behind it
    templ = android(tmp_path / "tp", app_script=APP + 'android { defaultConfig { applicationId = "${x}" } }\n')
    assert [v.app_id for v in project.read(templ).variants] == [None]

    v = lambda name, app_id, suffix="": Variant(":app", name, app_id, suffix)  # noqa: E731
    free, paid = v("freeDebug", "base.free", ".debug"), v("paidDebug", "base", ".debug")
    assert project.apk_variants([free, paid], "base.free.debug") == [free]
    assert project.apk_variants([free, paid], "base.free") == [free]  # a release APK
    assert project.apk_variants([free, paid], "com.other") == []
    odd = v("freeDebug", "base.free", None)  # a suffix that isn't a literal: the prefix rule
    assert project.apk_variants([odd, paid], "base.free.x") == [odd]
    unknown = v("debug", None)
    assert project.apk_variants([unknown], "any.thing") == [unknown]

    wiki = android(tmp_path / "wiki", settings="include ':app'\n", app_script="""plugins { id 'com.android.application' }
android {
    defaultConfig { applicationId 'org.wikipedia' }
    flavorDimensions = ['default']
    productFlavors {
        dev { applicationIdSuffix '.dev' }
        prod { versionName 'r' }
        alpha { applicationIdSuffix '.alpha' }
        beta { applicationIdSuffix '.beta' }
        fdroid { versionName 'fdroid' }
        custom { manifestPlaceholders = [customChannel: 'x'] }
    }
}
""")
    variants = project.read(wiki).variants
    assert [x.name for x in project.apk_variants(variants, "org.wikipedia")] == ["customDebug", "fdroidDebug",
                                                                                 "prodDebug"]
    assert [x.name for x in project.apk_variants(variants, "org.wikipedia.dev")] == ["devDebug"]


def test_unknown_stays_unknown(tmp_path):
    """What the build text can't read stays unknown, never a fact that refuses or splits a real app."""
    computed = android(tmp_path / "computed", settings='rootDir.listFiles().filter { it.isDirectory }'
                       '.forEach { include(it.name) }\n', **{"core/build.gradle.kts": 'plugins { id("com.android.library") }'})
    for given in (computed, computed / "app"):
        assert key(lambda: project.find_root(given))[0] == "migrate.no_app_module"
    single = write(tmp_path / "OpenTracks", {"build.gradle": "apply plugin: 'com.android.application'\nandroid { "
                                             "defaultConfig { applicationId 'de.x' } }\n"})
    assert project.find_root(single / "src") == single  # no settings file anywhere above: a one-project build
    assert project.read(single).variants[0].shown("OpenTracks") == "OpenTracks (debug)"

    def ids(script, apk, **more):
        root = android(tmp_path / f"p{len(list(tmp_path.iterdir()))}", app_script=script, **more)
        return [v.name for v in project.apk_variants(project.read(root).variants, apk)]

    literal = APP + 'android { defaultConfig { applicationId = "org.np" }\n'
    assert ids(literal + 'buildTypes { debug { if (x) { applicationIdSuffix = ".debug" } } } }\n', "org.np.debug")
    assert ids(literal + '}\nandroid.buildTypes.debug.applicationIdSuffix = ".debug"\n', "org.np.debug")
    assert ids(literal + 'buildTypes.configureEach { applicationIdSuffix = ".debug" } }\n', "org.np.debug")
    assert ids(literal + 'buildTypes.named("debug") { applicationIdSuffix = ".debug" } }\n', "org.np.debug")
    assert ids(literal + 'buildTypes { debug { applicationIdSuffix = ".debug" } } }\n', "org.np.other") == []  # read
    convention = ids('plugins { alias(libs.plugins.cm.app) }\nandroid { namespace = "com.cm.ns" }\n',
                     "com.cm.debug", **{"settings.gradle.kts": 'pluginManagement { includeBuild("logic") }\n'
                                        'include(":app")\n',
                                        "gradle/libs.versions.toml": '﻿[plugins]\ncm-app = { id = "cm.app" }\n'
                                        'android-app = { id = "com.android.application" }\n',
                                        "logic/build.gradle.kts": 'gradlePlugin { plugins { register("a") {\n'
                                        '  id = "cm.app"; implementationClass = "AppPlugin" } } }\n',
                                        "logic/src/main/kotlin/AppPlugin.kt":
                                        'target.pluginManager.apply(libs.findPlugin("android-app").get().get().pluginId)'})
    assert convention == ["debug"]  # the namespace isn't the app ID a convention plugin sets
    mention = android(tmp_path / "mention", app_script='plugins { alias(libs.plugins.cm.lib) }\n', **{
        "settings.gradle.kts": 'pluginManagement { includeBuild("logic") }\ninclude(":app")\n',
        "gradle/libs.versions.toml": '[plugins]\ncm-lib = { id = "cm.lib" }\n',
        "logic/build.gradle.kts": 'gradlePlugin { plugins { register("l") { id = "cm.lib"; implementationClass = "L" } '
                                  '} }\n',
        "logic/src/main/kotlin/L.kt": 'if (pluginManager.hasPlugin("com.android.application")) error("no")'})
    assert project.read(mention).variants == ()  # a mention isn't an apply
    nia = android(tmp_path / "nia", app_script='plugins { alias(libs.plugins.nia.app) }\n', **{
        "settings.gradle.kts": 'pluginManagement { includeBuild("build-logic") }\ninclude(":app")\n',
        "gradle/libs.versions.toml": '[plugins]\nnia-app = { id = "nia.app" }\n',
        "build-logic/convention/build.gradle.kts": 'gradlePlugin { plugins { register("a") {\n'
        '  id = libs.plugins.nia.app.get().pluginId\n  implementationClass = "AppPlugin" } } }\n',
        "build-logic/convention/src/main/kotlin/AppPlugin.kt": 'with(pluginManager) { apply("com.android.application") }'})
    assert [(v.module, v.app_id) for v in project.read(nia).variants] == [(":app", None)]  # registered through the catalog


@pytest.mark.symlinks
def test_fingerprint(tmp_path):
    """Gradle and IDE output never reads as a change; code, new files and link targets do, and no link is followed."""
    outside = write(tmp_path / "outside", {"secret.kt": "a", "dir/inner.kt": "b"})
    root = android(tmp_path / "Cool", **{"app/src/main/java/Main.kt": "class Main",
                                         "local.properties": "sdk.dir=/a", "app/build/intermediates/x.dex": "1",
                                         ".idea/workspace.xml": "<a/>", "app/app.iml": "<m/>",
                                         "app/.cxx/abi/x.o": "1", ".gradle/8.4/f.bin": "1",
                                         "captures/trace.json": "1", "app/captures/Shot.kt": "1"})
    (root / "link.kt").symlink_to(outside / "secret.kt")
    (root / "dirlink").symlink_to(outside / "dir")
    first, files = project.fingerprint(root)
    assert "link.kt" in files and "dirlink" in files and not any(k.startswith("dirlink/") for k in files)
    assert "app/captures/Shot.kt" in files and "captures/trace.json" not in files  # Studio's only at the root
    assert not any(k.startswith((".idea/", ".gradle/", "app/build/", "app/.cxx/"))
                   or k.endswith((".iml", "local.properties")) for k in files)

    for name in ("local.properties", "app/build/intermediates/x.dex", ".idea/workspace.xml", "app/app.iml",
                 "app/.cxx/abi/x.o"):
        (root / name).write_text("changed")
    (outside / "secret.kt").write_text("changed outside")  # behind the link: never read
    (outside / "dir/inner.kt").write_text("changed outside")
    assert project.fingerprint(root)[0] == first

    def changes(edit):
        before = project.fingerprint(root)[0]
        edit()
        return project.fingerprint(root)[0] != before

    assert changes(lambda: (root / "app/src/main/java/Main.kt").write_text("class Main { }"))
    assert changes(lambda: (root / "app/src/main/java/New.kt").write_text(""))
    assert changes(lambda: ((root / "link.kt").unlink(), (root / "link.kt").symlink_to(outside / "dir/inner.kt")))

    # the migrations folder inside the project: harmonify's own migrations, left out as the copy leaves them
    before = project.fingerprint(root)[0]
    write(root, {"work/migrations/Other_20261115-100000/record.json": "{}"})
    named = Path(str(tmp_path / "Cool" / "work" / ".." / "work" / "migrations"))  # as config gives it, unresolved
    assert project.fingerprint(root, named) == project.fingerprint(root, root / "work/migrations")
    assert project.fingerprint(root, named)[0] == before
    write(root, {"work/migrations/Other_20261115-100000/record.json": '{"changed": 1}', "work/Main.kt": ""})
    assert "work/Main.kt" in project.fingerprint(root, named)[1]  # beside it: still the project's
    assert project.fingerprint(root, tmp_path / "elsewhere")[1].keys() >= {"work/migrations/Other_20261115-100000/record.json"}
    write(root, {"migrations/Other_20261115-100000/record.json": "{}"})  # at the project's top too
    assert not any(k.startswith("migrations/") for k in project.fingerprint(root, root / "migrations")[1])
    (tmp_path / "linked").symlink_to(root / "migrations", target_is_directory=True)  # named through a link
    assert not any(k.startswith("migrations/") for k in project.fingerprint(root, tmp_path / "linked")[1])
    if (shouted := root / "MIGRATIONS").exists():  # a disk that ignores letter case (macOS's default): the same folder
        assert not any(k.startswith("migrations/") for k in project.fingerprint(root, shouted)[1])
    assert project.fingerprint(root, root / "not-made-yet")[1].keys() >= {"migrations/Other_20261115-100000/record.json"}

    write(root, {"app/build.gradle.kts": APP + 'android { defaultConfig { versionName = "2.1" } }\n'})
    assert project.read(root).variants[0].version_name == "2.1"
    write(root, {"app/build.gradle.kts": APP + "android { defaultConfig { versionName = v } }\n"})
    assert project.read(root).variants[0].version_name is None  # not a literal: unknown, never a guess


@pytest.mark.parametrize("names, key", [
    (["app/src/aux.kt"], "migrate.win_name"), (["res/CON"], "migrate.win_name"), (["x/com¹.txt"], "migrate.win_name"),
    (["x/a:b.kt"], "migrate.win_name"), (["x/dot."], "migrate.win_name"), (["x/space /a.kt"], "migrate.win_name"),
    (["x/\x1b[2Ja.kt"], "migrate.win_name"), (["app/A.kt", "app/a.kt"], "migrate.case_clash"),
    (["Src/a.kt", "src/b.kt"], "migrate.case_clash"), (["app\\Main.kt", "app/main.kt"], "migrate.case_clash"),
    (["app/src/auxiliary.kt", "app/console.kt", "Straße.kt", "STRASSE.kt", "a/.gitignore"], None)])
def test_windows_names(names, key, monkeypatch):
    """Names Windows can't store, or keeps as one, are refused before a copy or unpack, and printed escaped."""
    monkeypatch.setattr("sys.platform", "win32")
    if key is None:
        project.windows_names(names)
        return
    with pytest.raises(config.ConfigError) as e:
        project.windows_names(names)
    assert e.value.key == key and "\x1b" not in str(e.value)


def test_macos_names(monkeypatch):
    """APFS keeps names differing only in case or normalisation as one; names Windows refuses are fine on macOS."""
    monkeypatch.setattr("sys.platform", "darwin")
    project.windows_names(["res/CON", "x/a:b.kt", "x/dot."])
    for twins in (["app/A.kt", "app/a.kt"], ["caf\u00e9.kt", "cafe\u0301.kt"], ["Straße.kt", "STRASSE.kt"],
                  ["σ.kt", "ς.kt"]):  # each pair one name on APFS (host.apfs_key)
        with pytest.raises(config.ConfigError) as e:
            project.windows_names(twins)
        assert e.value.key == "migrate.case_clash.macos"


def test_a_zip_of_case_twins_is_refused_before_it_unpacks_on_macos(tmp_path, monkeypatch):
    """APFS would write app/a.kt over app/A.kt: migrate refuses such a zip before anything is unpacked."""
    import zipfile

    from harmonify.cli import migrate

    monkeypatch.setattr("sys.platform", "darwin")
    archive = tmp_path / "Cool.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Cool/settings.gradle", "include ':app'\n")
        z.writestr("Cool/app/A.kt", "one")
        z.writestr("Cool/app/a.kt", "two")
    with pytest.raises(config.ConfigError) as e:
        migrate._unpack(archive, tmp_path / "dest", tmp_path)
    assert e.value.key == "migrate.case_clash.macos" and not (tmp_path / "dest").exists()
