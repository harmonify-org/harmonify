import json
import os
import sys

import pytest

from harmonify import masking
from harmonify.android import project as project_mod
from harmonify.android import withhold
from harmonify.cli import migrate as migrate_cli
from harmonify.migration import finish, layout, secrets
from harmonify.migration.secrets import Account

from test_migrate import Harness, project, zipped

PEM_KEY = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nBKcwggSjAgEAAoIBAQC7\n-----END PRIVATE KEY-----\n"
LOCAL = (b"# written by Android Studio\r\nsdk.dir=/home/u/Android/Sdk\r\nMAPS_API_KEY = AIzaSyFAKE0123456789\r\n"
         b"server: https://example.com\r\n! a comment\r\ntoken=first-part-\\\r\n    second-part\r\nstorePass=hunter22\r\n"
         b"STORE_PASS=hunter33\r\nsigning.pass=hunter44\r\nauthToken=tok-123456\r\npassengerCount=4\r\nauthor=me\r\n"
         b"keyboardLayout=qwerty\r\n")


def write(root, files):
    for name, data in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return root


def fixture(root):
    return write(root, {
        "app/release.JKS": b"\xfe\xed\xfe\xed",
        ".env.local": "API_TOKEN=env-secret-123\n",
        "keystore.properties": "storeFile=release.jks\nstorePassword=store-pass-123\nkeyAlias=upload-key\n"
                               "keyPassword=key-pass-123\n",
        ".npmrc": "//registry.npmjs.org/:_authToken=npm-token-123\n",
        "app/src/main/assets/key.json": json.dumps({"type": "service_account", "private_key": PEM_KEY}),
        "notes/deploy.txt": "deploy with:\n" + PEM_KEY,
        "app/google-services.json": json.dumps({"project_info": {"project_id": "cool-123"}, "client": [
            {"api_key": [{"current_key": "AIzaSyGOOGLE0123456"}]}]}),
        "config.json": json.dumps({"theme": "dark", "keys": ["a"]}),
        "app/src/main/java/Crypto.kt": f'val key = """{PEM_KEY}"""',
        "app/src/main/res/values/strings.xml": '<resources><string name="api_key">AIzaSyRES</string></resources>',
        "local.properties": LOCAL,
    })


def test_what_the_ai_may_not_read(tmp_path):
    """Keys never reach the AI, code the migration needs is never hidden, and each value's origin is right."""
    root = fixture(tmp_path / "p")
    w = withhold.scan(root, allow_service=False)
    assert {f.path for f in w.files} == {"app/release.JKS", ".env.local", "keystore.properties", ".npmrc",
                                         "app/src/main/assets/key.json", "notes/deploy.txt",
                                         "app/google-services.json"}
    assert "app/google-services.json" not in {f.path for f in withhold.scan(root, allow_service=True).files}
    assert w.service == ("app/google-services.json",)

    data, names = withhold.rewrite_properties(LOCAL)
    assert names == ["MAPS_API_KEY", "token", "storePass", "STORE_PASS", "signing.pass", "authToken"]
    assert data == (b"# written by Android Studio\r\nsdk.dir=/home/u/Android/Sdk\r\nMAPS_API_KEY = <withheld>\r\n"
                    b"server: https://example.com\r\n! a comment\r\ntoken=<withheld>\r\nstorePass=<withheld>\r\n"
                    b"STORE_PASS=<withheld>\r\nsigning.pass=<withheld>\r\nauthToken=<withheld>\r\npassengerCount=4\r\n"
                    b"author=me\r\nkeyboardLayout=qwerty\r\n")
    assert w.replaced == (("local.properties", tuple(names)),)

    text = withhold.listing(w)
    assert "keystore.properties (key store settings): storeFile, storePassword, keyAlias, keyPassword" in text
    assert "client[0].api_key[0].current_key" in text and "local.properties: MAPS_API_KEY" in text
    found = withhold.values(root, allow_service=False)
    by_value = {k.value: k for k in found}
    assert not any(v in text for v in by_value)  # names only
    assert {"store-pass-123", "key-pass-123", "AIzaSyFAKE0123456789", "first-part-second-part", "env-secret-123",
            "npm-token-123", "AIzaSyGOOGLE0123456", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"} <= set(by_value)
    assert not {"upload-key", "release.jks", "/home/u/Android/Sdk", "<withheld>", "4"} & set(by_value)
    assert withhold.values(tmp_path / "gone", allow_service=False) == []

    mask = masking.Mask()
    for k in found:
        mask.add(k.what, k.value, k.origin, **k.params)
    kept = mask.text("store-pass-123 AIzaSyFAKE0123456789 AIzaSyGOOGLE0123456", keep={"project-readable"})
    assert kept == "****** AIzaSyFAKE0123456789 ******"  # only what stays in the AI's own copy is left
    allowed = {k.value: k.origin for k in withhold.values(root, allow_service=True)}
    assert allowed["AIzaSyGOOGLE0123456"] == "project-readable"


CERT = "-----BEGIN CERTIFICATE-----\nMIIDdzCCAl+gAwIBAgIEAgAAuTANBgkqhkiG9w0BAQUFADBa\n-----END CERTIFICATE-----\n"


def test_a_public_certificate_bundle_stays(tmp_path):
    """A CA bundle the app loads at run time stays in the AI's copy: withholding it breaks TLS in the migrated app."""
    root = write(tmp_path / "p", {"app/src/main/assets/cacert.pem": CERT * 3, "certs/server.crt": CERT,
                                  "certs/ca.cer": CERT, "certs/client.key": CERT})
    assert withhold.scan(root, allow_service=False).files == ()


def test_a_private_key_is_withheld_whatever_its_extension(tmp_path):
    """A PEM private key goes, also beside certificates in one file; a binary key store goes without a look inside."""
    root = write(tmp_path / "p", {"certs/server.key": PEM_KEY, "certs/bundle.pem": CERT + PEM_KEY,
                                  "certs/server.crt": PEM_KEY, "app/trust.bks": b"\x00\x00\x00\x02",
                                  "certs/upload.p8": b"\x30\x82"})
    assert {(f.path, f.kind) for f in withhold.scan(root, allow_service=False).files} == {
        ("certs/server.key", "private_key"), ("certs/bundle.pem", "private_key"), ("certs/server.crt", "private_key"),
        ("app/trust.bks", "keystore"), ("certs/upload.p8", "private_key")}


def test_the_copies_and_the_rules_still_continue(tmp_path, monkeypatch, capsys):
    """original/ is the whole project, source/ lacks the withheld files, and the fingerprint is the project's."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = fixture(project(tmp_path / "CoolMall"))
    code, out = migrate(root)
    assert code == 0, out
    assert "Kept out of the AI's copy of your project" in out and "local.properties (MAPS_API_KEY, token" in out
    [(m, record)] = migrate.runs
    everything = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    assert sorted(str(p.relative_to(m.original)) for p in m.original.rglob("*") if p.is_file()) == everything
    # Windows: a folder's read-only attribute never stops a write inside it; its files' does
    assert not any(os.access(p, os.W_OK) for p in m.original.rglob("*") if os.name != "nt" or p.is_file())
    source = m.work / "source"
    assert not (source / "keystore.properties").exists() and not (source / "app/google-services.json").exists()
    assert b"MAPS_API_KEY = <withheld>" in (source / "local.properties").read_bytes()
    assert "keystore.properties" in (source / withhold.LISTING).read_text()
    assert record["fingerprint"] == project_mod.fingerprint(root)[0] and record["withheld"]["count"] == 7
    migrate.asked.clear()
    code, out = migrate(root, "--continue")
    assert code == 0 and f"Continuing {m.name}" in out and migrate.asked == []  # no "changed" question

    (root / "app/build.gradle").write_text((root / "app/build.gradle").read_text().replace("cool", "zipped"))
    zipped_project = zipped(tmp_path / "Zipped.zip", {f"Zipped/{p.relative_to(root)}": p.read_bytes()
                                                      for p in root.rglob("*") if p.is_file()})
    migrate.answer = True  # unpack it
    code, out = migrate(zipped_project)
    z = migrate.runs[-1][0]
    assert code == 0 and z != m, out
    assert (z.original / "keystore.properties").exists() and not (z.work / "source/keystore.properties").exists()
    migrate.asked.clear()
    code, out = migrate(zipped_project, "--continue")
    assert code == 0 and f"Continuing {z.name}" in out and migrate.asked == []
    signer = type("S", (), {"key_pwd": "fake-key-1", "keystore_pwd": "fake-store-1"})()
    assert migrate_cli.build_mask(m, record, signer, []).text("store-pass-123 AIzaSyFAKE0123456789") == "****** ******"
    # done: step 8 deletes both copies with the key files, and at_done forgets the account
    secrets.put_accounts(record["id"], [Account("tester", "secret-1")])
    (m.build_copy / "app").mkdir(parents=True)
    (m.data / "android-build").mkdir()  # the build-fix agent's last good APK holds the withheld values too
    (m.data / "android-build/ok.apk").write_bytes(b"apk")
    (m.history / "objects").mkdir(parents=True)  # the project's Git history: no file contents, gone all the same
    for x in (m, z):  # an original app harmonify built goes at done; one the user gave stays
        (x.records / "original-app.apk").write_bytes(b"apk")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_apk_built": True})
    finish.finish(m)
    migrate_cli.at_done(m, record)
    migrate_cli.at_done(z, layout.open(z.folder)[1])
    assert not m.original.exists() and not m.build_copy.exists() and not secrets.has_account(record["id"])
    assert not (m.data / "android-build").exists() and not m.history.exists()
    assert not (m.records / "original-app.apk").exists() and (z.records / "original-app.apk").exists()
    assert (m.work / "source/local.properties").exists()


def test_a_properties_file_too_large_to_check_goes_whole(tmp_path):
    """Its values can't be read to replace or mask, so the whole file stays out: never into source/ unmasked."""
    root = write(tmp_path / "p", {"secrets.properties": b"api.token=tok-123456\n" + b"#" * withhold.MAX_READ})
    w = withhold.scan(root, allow_service=False)
    assert [(f.path, f.kind) for f in w.files] == [("secrets.properties", "unchecked")] and w.replaced == ()
    assert "secrets.properties (settings too large or unreadable to check for keys)" in withhold.listing(w)


def test_a_properties_value_is_masked_as_java_reads_it(tmp_path):
    """A properties value is masked as Java decodes and Gradle prints it (\\u escapes, \\\\, \\=, continued lines)."""
    root = write(tmp_path / "p", {"local.properties": b"api.token = s\\u00e9cret\\=\\\\x-\\\n    123\n"})
    [k] = withhold.values(root, allow_service=False)
    assert k.value == "sécret=\\x-123"


def test_an_env_secret_is_masked_as_utf_8(tmp_path):
    """A non-ASCII secret in .env is UTF-8; read as Latin-1 its mask form would never match what a build prints."""
    root = write(tmp_path / "p", {".env": "API_TOKEN=gizli-\u015fifre-123\n".encode() + b"OTHER_KEY=caf\xe9-bytes\n"})
    assert {k.value for k in withhold.values(root, allow_service=False)} == {"gizli-\u015fifre-123", "caf\u00e9-bytes"}


def test_an_escaped_emoji_is_masked_as_java_prints_it(tmp_path):
    """An emoji written as two \\u escapes is masked as Java prints it; a lone surrogate from JSON never crashes it."""
    root = write(tmp_path / "p", {"local.properties": b"api.token=pre-\\uD83D\\uDE00-secret\n"})
    mask = masking.Mask()
    for k in withhold.values(root, allow_service=False):
        mask.add(k.what, k.value, k.origin, **k.params)
    mask.add("secret.what.project", json.loads('"lone-\\ud83d-secret"'), "project-withheld", entry="k", file="f")
    assert mask.text("token is pre-\U0001F600-secret") == "token is ******"
    assert mask.text("lone-�-secret") == "******"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux keeps a file name that isn't UTF-8")
def test_the_withheld_list_takes_names_that_arent_utf_8(tmp_path):
    """A lone surrogate in a withheld JSON key or a non-UTF-8 file name never crashes writing the agent's list."""
    from types import SimpleNamespace

    from harmonify.migration import scaffold

    root = write(tmp_path / "p", {"app/key.json": '{"\\ud800": {"private_key": "x"}}', "app/Main.kt": "fun main()"})
    os.close(os.open(os.fsencode(root / "app") + b"/release\xff.jks", os.O_CREAT | os.O_WRONLY))
    m = SimpleNamespace(original=root, work=tmp_path / "work")
    m.work.mkdir()
    scaffold.derive_source(m, w := withhold.scan(root, allow_service=False))
    assert len(w.files) == 2 and "private_key" in (m.work / "source" / withhold.LISTING).read_text()


def test_a_lone_surrogate_in_a_properties_file_reads_as_java_prints_it(tmp_path):
    """An escaped lone surrogate in a properties file reads as U+FFFD, as Java prints it; only the mask takes it raw."""
    from harmonify.android import needs
    from harmonify.toolchain import gradle

    root = write(tmp_path / "p", {"gradle/wrapper/gradle-wrapper.properties":
                                  "distributionUrl=https\\://x.invalid/\\uD800/gradle-8.4-bin.zip\n"})
    url, _ = needs._wrapper(root)
    assert url == "https://x.invalid/�/gradle-8.4-bin.zip" and gradle.key(url, None)


PLIST = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>API_KEY</key><string>AIzaSyFakeKey0123456789abcdefghijklmn</string>
<key>BUNDLE_ID</key><string>com.x.app</string></dict></plist>"""


def test_ios_files_the_ai_may_not_read(tmp_path):
    """Firebase's iOS settings file and a provisioning profile go like their Android twins."""
    (tmp_path / "App").mkdir()
    (tmp_path / "App/GoogleService-Info.plist").write_bytes(PLIST)
    (tmp_path / "App/Dev.mobileprovision").write_bytes(b"\x30\x82binary")
    (tmp_path / "App/Info.plist").write_bytes(PLIST.replace(b"API_KEY", b"CFBundleName"))
    w = withhold.scan(tmp_path, allow_service=False)
    assert {(f.path, f.kind) for f in w.files} == {("App/GoogleService-Info.plist", "service"),
                                                  ("App/Dev.mobileprovision", "keystore")}
    assert next(f for f in w.files if f.kind == "service").entries == ("API_KEY", "BUNDLE_ID")  # names, never values
    assert w.service == ("App/GoogleService-Info.plist",)
    masked = {k.value for k in withhold.values(tmp_path, allow_service=False)}
    assert "AIzaSyFakeKey0123456789abcdefghijklmn" in masked
    assert withhold.scan(tmp_path, allow_service=True).replaced == ()  # allowed: Firebase gets its API_KEY whole


def test_xcconfig_secret_rewritten(tmp_path):
    (tmp_path / "Config").mkdir()
    (tmp_path / "Config/Secrets.xcconfig").write_bytes(b"API_TOKEN = s3cr3t-T0ken-value\nPRODUCT_NAME = Weather\n")
    w = withhold.scan(tmp_path, allow_service=False)
    assert w.replaced == (("Config/Secrets.xcconfig", ("API_TOKEN",)),)
    data, names = withhold.rewrite_properties((tmp_path / "Config/Secrets.xcconfig").read_bytes(), xcconfig=True)
    assert b"s3cr3t" not in data and b"PRODUCT_NAME = Weather" in data
    assert "s3cr3t-T0ken-value" in {k.value for k in withhold.values(tmp_path, allow_service=False)}


XCCONFIG = (b"// API_TOKEN = old-T0ken-value\n"
            b"API_KEY = live-K3y-value // prod\n"
            b"API_SECRET[sdk=iphoneos*][arch=arm64] = cond-S3cret-value\n"
            b'AUTH_HEADER = "Bearer a//b-T0ken"\n'
            b'// Settings for the app\n#include "Base.xcconfig"\nPRODUCT_NAME = Weather\n')


def test_xcconfig_comments_and_conditions(tmp_path):
    """An .xcconfig's `//` comments and `KEY[sdk=...]` conditions read as Xcode reads them; commented secrets go too."""
    from types import SimpleNamespace

    from harmonify.migration import scaffold

    root = write(tmp_path / "p", {"Config/Secrets.xcconfig": XCCONFIG})
    w = withhold.scan(root, allow_service=False)
    assert w.replaced == (("Config/Secrets.xcconfig", ("API_TOKEN", "API_KEY", "API_SECRET", "AUTH_HEADER")),)
    m = SimpleNamespace(original=root, work=tmp_path / "work")
    m.work.mkdir()
    scaffold.derive_source(m, w)
    assert (m.work / "source/Config/Secrets.xcconfig").read_bytes() == (
        b"// API_TOKEN = <withheld>\nAPI_KEY = <withheld>\nAPI_SECRET[sdk=iphoneos*][arch=arm64] = <withheld>\n"
        b'AUTH_HEADER = <withheld>\n// Settings for the app\n#include "Base.xcconfig"\nPRODUCT_NAME = Weather\n')
    masked = {k.value for k in withhold.values(root, allow_service=False)}
    assert {"old-T0ken-value", "live-K3y-value", "cond-S3cret-value", '"Bearer a//b-T0ken"'} <= masked
    assert not any("// prod" in v or "sdk=" in v for v in masked)


def test_xcconfig_continued_values_and_spaced_conditions(tmp_path):
    """A continued .xcconfig value with spaced conditions: every line of it leaves the copy, and the value is masked."""
    data, names = withhold.rewrite_properties(
        b"API_KEY = \\\n    AIzaSyD-continued-secret-123\nAPI_TOKEN = first-half\\\nsecond-half\n"
        b"API_SECRET [sdk=iphonesimulator*] [arch=arm64] = spaced-S3cret\nPRODUCT_NAME = Weather\n", xcconfig=True)
    assert names == ["API_KEY", "API_TOKEN", "API_SECRET"]
    assert data == (b"API_KEY = <withheld>\nAPI_TOKEN = <withheld>\n"
                    b"API_SECRET [sdk=iphonesimulator*] [arch=arm64] = <withheld>\nPRODUCT_NAME = Weather\n")
    (tmp_path / "Secrets.xcconfig").write_bytes(b"API_TOKEN = first-half \\\n  second-half;\n")
    assert "first-half second-half" in {k.value for k in withhold.values(tmp_path, allow_service=False)}  # Xcode's join


@pytest.mark.parametrize("text", [
    "\vAPI_SECRET = S3cretT0kenValue\n",  # Xcode's whitespace: \v and \f too
    "API_SECRET\f= S3cretT0kenValue\n",
    "PRODUCT_NAME = W API_SECRET = S3cretT0kenValue\n",  # U+2028 and U+2029 end a line for Xcode
    "PRODUCT_NAME = W API_SECRET = S3cretT0kenValue\n",
    'FOO = "a//b" \\\nAPI_SECRET = S3cretT0kenValue\n',  # Xcode cuts at any `//`: FOO doesn't go on, nor below
    "HOME_URL = https://x.example \\\nAPI_SECRET = S3cretT0kenValue\n",
    "// FOO = a \\\nAPI_SECRET = S3cretT0kenValue\n",  # a comment never goes on
])
def test_xcconfig_lines_end_where_xcode_ends_them(text):
    """Each entry ends where Xcode's parser ends it, so none hides the next line's secret from the rewrite."""
    data, names = withhold.rewrite_properties(text.encode(), xcconfig=True)
    assert "API_SECRET" in names and b"S3cretT0kenValue" not in data


def test_xcconfig_mask_trims_a_semicolon_as_xcode_does(tmp_path):
    (tmp_path / "Secrets.xcconfig").write_bytes(b"API_TOKEN = private-token-123 ;\n")
    assert {k.value for k in withhold.values(tmp_path, allow_service=False)} == {"private-token-123"}


def test_xcconfig_mask_is_the_value_xcode_uses(tmp_path):
    """A last line's backslash is dropped, and `$()` (how an .xcconfig writes a URL's `//`) expands to nothing."""
    (tmp_path / "Secrets.xcconfig").write_bytes(b"X_TOKEN_URL = https:/$()/host.example/t0ken\nAPI_TOKEN = last-T0ken \\")
    masked = {k.value for k in withhold.values(tmp_path, allow_service=False)}
    assert masked == {"https://host.example/t0ken", "last-T0ken"}


def test_infoplist_keys_in_an_xcconfig_are_no_secrets(tmp_path):
    """INFOPLIST_KEY_<key> sets an Info.plist key: the app's name and permission texts stay in the AI's copy."""
    text = (b"INFOPLIST_KEY_CFBundleDisplayName = Weather Now\n"
            b"INFOPLIST_KEY_NSLocationWhenInUseUsageDescription = Shows the weather where you are\n"
            b"API_KEY = live-K3y-value\n")
    data, names = withhold.rewrite_properties(text, xcconfig=True)
    assert names == ["API_KEY"] and b"Weather Now" in data and b"where you are" in data
    (tmp_path / "App.xcconfig").write_bytes(text)
    assert {k.value for k in withhold.values(tmp_path, allow_service=False)} == {"live-K3y-value"}

def test_xcconfig_url_value_is_masked_whole(tmp_path):
    """An .xcconfig URL value is withheld and masked whole, never as a bare `https:` that would hide every URL."""
    (tmp_path / "Secrets.xcconfig").write_bytes(b"AUTH_URL = https://auth.example.com/oauth?token=S3cretT0ken\n")
    data, names = withhold.rewrite_properties((tmp_path / "Secrets.xcconfig").read_bytes(), xcconfig=True)
    assert names == ["AUTH_URL"] and data == b"AUTH_URL = <withheld>\n"
    masked = {k.value for k in withhold.values(tmp_path, allow_service=False)}
    assert masked == {"https://auth.example.com/oauth?token=S3cretT0ken"}

def test_properties_keep_their_own_rules(tmp_path):
    """A `//` in a .properties file is no comment: the whole value is the secret, as Java reads it."""
    data, names = withhold.rewrite_properties(b"API_KEY = live-K3y-value // prod\n")
    assert names == ["API_KEY"] and data == b"API_KEY = <withheld>\n"
    (tmp_path / "gradle.properties").write_bytes(b"API_KEY = live-K3y-value // prod\n")
    assert "live-K3y-value // prod" in {k.value for k in withhold.values(tmp_path, allow_service=False)}


def test_xcode_noise_is_no_change_and_never_copied(tmp_path):
    """Xcode's UserInterfaceState.xcuserstate is no change, and DerivedData and SwiftPM's .build are build output."""
    (tmp_path / "Package.swift").write_text("//\n")
    assert {"DerivedData", ".build"} <= project_mod.skip(tmp_path, ["DerivedData", ".build", "App.xcodeproj"])
    assert "UserInterfaceState.xcuserstate" in project_mod._fingerprint_skip(str(tmp_path), tmp_path,
                                                                            ["UserInterfaceState.xcuserstate", "a.swift"])


def test_android_projects_keep_build_and_derived_data(tmp_path):
    """Only SwiftPM's .build and Xcode's DerivedData beside their Apple files are build output; Android's are copied."""
    import zipfile

    root = project(tmp_path / "p")
    assert project_mod.skip(root, [".build", "DerivedData", "app"]) == set()
    z = zipped(tmp_path / "a.zip", {"p/.build/x": "1", "p/DerivedData/y": "2", "p/settings.gradle": "",
                                    "ios/Package.swift": "", "ios/.build/z": "3", "ios/A.xcodeproj/p": "",
                                    "ios/DerivedData/w": "4"})
    with zipfile.ZipFile(z) as f:
        names = {i.filename for i in project_mod.zip_members(f)}
    assert {"p/.build/x", "p/DerivedData/y"} <= names and not {"ios/.build/z", "ios/DerivedData/w"} & names


def test_xcuserdata_is_no_change_but_copied(tmp_path):
    """Xcode's xcuserdata/ is no change to the project, but the copy still holds it."""
    user = "A.xcodeproj/xcuserdata/me.xcuserdatad/xcschemes/xcschememanagement.plist"
    write(tmp_path, {"A.xcodeproj/project.pbxproj": "{}", user: "<plist/>"})
    before = project_mod.fingerprint(tmp_path)[0]
    (tmp_path / user).write_text("<plist>changed</plist>")
    assert project_mod.fingerprint(tmp_path)[0] == before
    (tmp_path / "A.xcodeproj/project.pbxproj").write_text("{ changed }")
    assert project_mod.fingerprint(tmp_path)[0] != before
    assert "xcuserdata" not in project_mod.skip(tmp_path / "A.xcodeproj", ["xcuserdata", "project.pbxproj"])


@pytest.mark.parametrize("broken", [PLIST[:120], PLIST.replace(b"<string>com.x.app</string>", b"<date>nope</date>"),
                                    b"<<<<<<< HEAD\n" + PLIST])
def test_a_broken_plist_never_stops_the_scan(tmp_path, broken):
    (tmp_path / "GoogleService-Info.plist").write_bytes(broken)
    assert [f.path for f in withhold.scan(tmp_path, allow_service=False).files] == ["GoogleService-Info.plist"]
    withhold.values(tmp_path, allow_service=False)  # no exception


@pytest.mark.parametrize("name, level, depth", [("GoogleService-Info.plist", lambda t: [t, t], 21),
                                               ("GoogleService-Info.plist", lambda t: {"k" * 4000: t, "K" * 4000: t}, 13),
                                               ("Info.plist", lambda t: [t, t], 21)])
def test_a_plist_reusing_one_container_never_stalls_the_scan(tmp_path, name, level, depth):
    """A binary plist reusing one container everywhere reads as broken without stalling; key files still go by name."""
    import plistlib
    import time
    tree: object = ["AIzaSyFakeKey0123456789abcdefghijklmn"]
    for _ in range(depth):  # the dict's: few paths (8192), but 400 MB of path text
        tree = level(tree)
    (tmp_path / name).write_bytes(plistlib.dumps({"ApiKey": tree} if name == "Info.plist" else tree,
                                                 fmt=plistlib.FMT_BINARY))
    assert (tmp_path / name).stat().st_size < 10_000
    start = time.monotonic()
    w = withhold.scan(tmp_path, allow_service=False)
    assert [(f.path, f.entries) for f in w.files] == ([] if name == "Info.plist" else [(name, ())])
    withhold.values(tmp_path, allow_service=False)
    assert time.monotonic() - start < 10



@pytest.mark.parametrize("name", ["GoogleService-Info-Dev.plist", "GoogleService-Info.dev.plist",
                                  "GoogleService-Info_Prod.plist", "Dev-GoogleService-Info.plist"])
def test_firebase_environment_plists_withheld(tmp_path, name):
    """Apps with several environments keep GoogleService-Info-Dev.plist, .dev, _Prod, Dev-… beside each other."""
    (tmp_path / name).write_bytes(PLIST)
    w = withhold.scan(tmp_path, allow_service=False)
    assert [(f.path, f.kind) for f in w.files] == [(name, "service")]
    assert "AIzaSyFakeKey0123456789abcdefghijklmn" in {k.value for k in withhold.values(tmp_path, allow_service=False)}


def test_a_secrets_plist_is_withheld(tmp_path):
    """Secrets.plist and Keys.plist are withheld and masked like a secret JSON file; Info.plist and Settings.bundle stay."""
    import plistlib
    secret = {"STRIPE_SECRET_KEY": "fake-payments-value", "API_TOKEN": "fake-token-value", "BaseURL": "https://x"}
    (tmp_path / "App/Settings.bundle").mkdir(parents=True)
    (tmp_path / "App/Secrets.plist").write_bytes(plistlib.dumps(secret))
    (tmp_path / "App/Info.plist").write_bytes(plistlib.dumps({"GMSApiKey": "AIzaInfoKey0123456789"}))
    (tmp_path / "App/Settings.bundle/Root.plist").write_bytes(plistlib.dumps(
        {"PreferenceSpecifiers": [{"Key": "username_preference", "Title": "Name"}]}))
    w = withhold.scan(tmp_path, allow_service=False)
    assert [(f.path, f.kind, f.entries) for f in w.files] == [
        ("App/Secrets.plist", "credentials", ("API_TOKEN", "BaseURL", "STRIPE_SECRET_KEY"))]
    masked = {k.value for k in withhold.values(tmp_path, allow_service=False)}
    assert {"fake-payments-value", "fake-token-value", "AIzaInfoKey0123456789"} <= masked and "https://x" not in masked


@pytest.mark.parametrize("fmt", ["FMT_XML", "FMT_BINARY"])
def test_info_plist_client_keys_are_withheld_in_the_copy(tmp_path, fmt):
    """An Info.plist stays, but the SDK keys read from it go as <withheld> in its own format and are masked."""
    import plistlib
    from types import SimpleNamespace

    from harmonify.migration import scaffold

    info = {"CFBundleName": "Weather", "GMSApiKey": "AIzaFakeMaps0123456789", "FacebookAppID": "1234567890",
            "FacebookClientToken": "fakeclienttoken0123", "branch_key": {"live": "key_live_fake0123", "test": "$(BR)"},
            "WPAuthKeychainServiceName": "public-api.wordpress.com",  # WordPress's: a host, no key
            "NSAppTransportSecurity": {"NSExceptionDomains": {"auth.example.com": {"NSExceptionMinimumTLSVersion":
                                                                                    "TLSv1.2"}}},
            "CFBundleDocumentTypes": [{"CFBundleTypeName": "Store", "NSPersistentStoreTypeKey": "SQLite"}],
            "bugsnag": {"apiKey": "fakebugsnag0123456789abcdef", "releaseStage": "production"},
            "bugsnag.apiKey": "$(BUGSNAG)",  # a name like a nested path: kept, its nested namesake withheld
            "": {"apiKey": "fakeemptyname0123456789"}, "file": {"apiKey": "fakefilekey0123456789"},
            "MBXAccessToken": ""}
    root = tmp_path / "p"
    (root / "App").mkdir(parents=True)
    (root / "App/Info.plist").write_bytes(plistlib.dumps(info, fmt=getattr(plistlib, fmt)))
    (root / "App/Info-Debug.plist").write_bytes(plistlib.dumps({"FacebookClientToken": "$(FB_TOKEN)"}))
    w = withhold.scan(root, allow_service=False)
    assert w.files == () and w.replaced == (
        ("App/Info.plist", (".apiKey", "FacebookClientToken", "GMSApiKey", "branch_key.live", "bugsnag.apiKey",
                            "file.apiKey")),)
    m = SimpleNamespace(original=root, work=tmp_path / "work")
    m.work.mkdir()
    scaffold.derive_source(m, w)
    copy = (m.work / "source/App/Info.plist").read_bytes()
    assert copy.startswith(b"bplist") == (fmt == "FMT_BINARY")
    assert plistlib.loads(copy) == info | {"GMSApiKey": "<withheld>", "FacebookClientToken": "<withheld>",
                                           "branch_key": {"live": "<withheld>", "test": "$(BR)"},
                                           "bugsnag": {"apiKey": "<withheld>", "releaseStage": "production"},
                                           "": {"apiKey": "<withheld>"}, "file": {"apiKey": "<withheld>"}}
    assert (m.work / "source/App/Info-Debug.plist").read_bytes() == (root / "App/Info-Debug.plist").read_bytes()
    masked = {k.value for k in withhold.values(root, allow_service=False)}
    assert {"AIzaFakeMaps0123456789", "fakeclienttoken0123", "key_live_fake0123", "fakebugsnag0123456789abcdef",
            "fakeemptyname0123456789", "fakefilekey0123456789"} <= masked  # judged by its own name, not `file.apiKey`
    assert not masked & {"$(FB_TOKEN)", "$(BR)", "$(BUGSNAG)", "TLSv1.2", "1234567890", "SQLite", "production",
                         "public-api.wordpress.com"}


@pytest.mark.parametrize("kind", ["big integer", "non-string key"])
def test_an_info_plist_that_cant_be_written_again_goes_whole(tmp_path, kind):
    """An Info.plist plistlib can't write again is withheld whole, its keys still masked, and the scan never stops."""
    import plistlib
    from types import SimpleNamespace

    from harmonify.migration import scaffold

    branch = {"live": "key_live_fake0123", "test": "key_test_fake0123"}
    if kind == "big integer":
        data = plistlib.dumps({"GMSApiKey": "AIzaFakeMaps0123456789", "branch_key": branch, "accounts": [{"password": "fakepassword0123"}],
                              "n": 1}).replace(
            b"<integer>1</integer>", b"<integer>18446744073709551616</integer>")
    else:  # the one-letter key's string object (0x51 'k') made an integer (0x10 7), the same two bytes
        data = plistlib.dumps({"GMSApiKey": "AIzaFakeMaps0123456789", "branch_key": branch,
                               "accounts": [{"password": "fakepassword0123"}], "k": "v"},
                              fmt=plistlib.FMT_BINARY)
        assert data.count(b"\x51k") == 1
        data = data.replace(b"\x51k", b"\x10\x07")
    assert 7 in plistlib.loads(data) or kind == "big integer"
    root = tmp_path / "p"
    (root / "App").mkdir(parents=True)
    (root / "App/Info.plist").write_bytes(data)
    w = withhold.scan(root, allow_service=False)
    assert [(f.path, f.kind) for f in w.files] == [("App/Info.plist", "unchecked")] and w.replaced == ()
    m = SimpleNamespace(original=root, work=tmp_path / "work")
    m.work.mkdir()
    scaffold.derive_source(m, w)
    assert not (m.work / "source/App/Info.plist").exists()
    masked = {k.value: k.origin for k in withhold.values(root, allow_service=False)}
    keys = ("AIzaFakeMaps0123456789", "key_live_fake0123", "key_test_fake0123", "fakepassword0123")
    assert {v: masked.get(v) for v in keys} == dict.fromkeys(keys, "project-withheld")


def test_per_configuration_info_plists_stay_and_key_files_go_by_name(tmp_path):
    """Info-Debug.plist stays as the app's Info.plist; a Keys.plist keyed by service name is a key file by its name."""
    import plistlib
    (tmp_path / "Info-Debug.plist").write_bytes(plistlib.dumps({"FacebookClientToken": "$(FB_TOKEN)"}))
    for name in ("APIKeys.plist", "Keys-Debug.plist", "APIKeys.dev.plist", "APIKey.plist", "ApiKey-Debug.plist",
                 "Hotkey.plist"):
        (tmp_path / name).write_bytes(plistlib.dumps({"OpenWeather": "0123456789abcdef"}))
    w = withhold.scan(tmp_path, allow_service=False)
    assert sorted((f.path, f.kind) for f in w.files) == [
        ("APIKey.plist", "credentials"), ("APIKeys.dev.plist", "credentials"), ("APIKeys.plist", "credentials"),
        ("ApiKey-Debug.plist", "credentials"), ("Keys-Debug.plist", "credentials")]
    assert w.replaced == ()  # the Info-Debug.plist's $(FB_TOKEN) is no key
