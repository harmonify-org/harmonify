import hashlib
import os
import plistlib
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from harmonify import config
from harmonify.ios import signing
from harmonify.toolchain import xcode

TEAM, PHONE = "TEAM000001", "00000000-0000000000000001"
CERT = b"a development certificate"


def _profile(path: Path, *, days: float = 6, devices=(PHONE,), groups=(), keychain=(f"{TEAM}.*",)) -> Path:
    """A provisioning profile as Xcode writes one: a plist inside a CMS envelope (stand-in bytes around it)."""
    ents = {"application-identifier": f"{TEAM}.dev.harmonify.x", "keychain-access-groups": list(keychain),
            "get-task-allow": True}
    if groups:
        ents["com.apple.security.application-groups"] = list(groups)
    body = plistlib.dumps({"TeamIdentifier": [TEAM], "ApplicationIdentifierPrefix": [TEAM], "Entitlements": ents,
                           "ProvisionedDevices": list(devices), "DeveloperCertificates": [CERT],
                           "ExpirationDate": datetime.now(timezone.utc) + timedelta(days=days)})
    path.write_bytes(b"0\x80\x06\x09*\x86H" + body + b"\x00\xa0\x82")
    return path


class Tools:
    """security, codesign and xcodebuild as the Mac answers them; `fetched` is the profile Xcode would make."""

    def __init__(self, tmp: Path):
        self.calls: list[list[str]] = []
        self.signed: dict = {}
        self.xcodebuild_out = "** BUILD SUCCEEDED **"
        self.fetched = tmp / "fetched.mobileprovision"

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        out = ""
        if argv[:2] == ["/usr/bin/security", "find-identity"]:
            sha = hashlib.sha1(CERT).hexdigest().upper()
            out = f'  1) {"0" * 40} "Apple Development: someone else"\n  2) {sha} "Apple Development: me (X)"\n'
        elif argv[0] == "/usr/bin/codesign" and "--entitlements" in argv:
            self.signed = plistlib.loads(Path(argv[argv.index("--entitlements") + 1]).read_bytes())
        elif argv[0] == "/usr/bin/xcodebuild":
            dd = Path(argv[argv.index("-derivedDataPath") + 1])
            if "SUCCEEDED" in self.xcodebuild_out:
                app = dd / "Build/Products/Debug-iphoneos/Stub.app"
                app.mkdir(parents=True)
                (app / "embedded.mobileprovision").write_bytes(self.fetched.read_bytes())
            out = self.xcodebuild_out
        return subprocess.CompletedProcess(argv, 0 if "FAILED" not in out else 65, out, "")


@pytest.fixture
def tools(monkeypatch, tmp_path):
    t = Tools(tmp_path)
    monkeypatch.setattr(signing.subprocess, "run", t)
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26))
    return t


def test_bundle_id_is_fixed_per_team_and_app():
    """The same app on the same team always gets the same bundle ID under harmonify's prefix; others get another."""
    wiki = signing.bundle_id(TEAM, "original", "org.wikimedia.wikipedia")
    assert wiki == signing.bundle_id(TEAM, "original", "org.wikimedia.wikipedia")
    assert wiki != signing.bundle_id(TEAM, "original", "com.ranchero.NetNewsWire")
    assert wiki != signing.bundle_id("TEAM000002", "original", "org.wikimedia.wikipedia")
    assert wiki.startswith("dev.harmonify.team000001.") and re.fullmatch(r"[A-Za-z0-9.-]{1,155}", wiki)
    assert signing.bundle_id(TEAM, "wda") == "dev.harmonify.team000001.wda"


def test_requested_reads_entitlements_file_from_build_settings(tmp_path):
    (tmp_path / "App").mkdir()
    (tmp_path / "App/App.entitlements").write_bytes(plistlib.dumps({
        "keychain-access-groups": ["$(AppIdentifierPrefix)$(PRODUCT_BUNDLE_IDENTIFIER)", "${ORG}.shared"],
        "com.apple.security.application-groups": ["group.${ORG}.app"]}))
    settings = {"CODE_SIGN_ENTITLEMENTS": "App/App.entitlements", "SRCROOT": str(tmp_path),
                "PRODUCT_BUNDLE_IDENTIFIER": "com.foo.app", "ORG": "com.foo"}
    assert signing.requested(settings, tmp_path) == {
        "keychain-access-groups": ["$(AppIdentifierPrefix)com.foo.app", "com.foo.shared"],
        "com.apple.security.application-groups": ["group.com.foo.app"]}
    assert signing.requested({"SRCROOT": str(tmp_path)}, tmp_path) == {}  # no entitlements file: asks for nothing


@pytest.mark.skipif(sys.platform == "win32", reason="iOS builds run on a Mac")
@pytest.mark.parametrize("name", ["/etc/hosts", "../outside.plist", "App/link.plist", "App/fifo"])
def test_requested_reads_only_a_regular_file_in_the_build_copy(tmp_path, name):
    """An entitlements path outside the build copy, a link out of it or a FIFO is never read."""
    copy = tmp_path / "copy"
    (copy / "App").mkdir(parents=True)
    (tmp_path / "outside.plist").write_bytes(plistlib.dumps({"aps-environment": "development"}))
    (copy / "App/link.plist").symlink_to(tmp_path / "outside.plist")
    os.mkfifo(copy / "App/fifo")
    with pytest.raises(ValueError):
        signing.requested({"CODE_SIGN_ENTITLEMENTS": name, "SRCROOT": str(copy)}, copy)


def test_for_team_resolves_prefix_and_renames_groups():
    groups = signing.renamed_groups(["group.com.foo", "group.com.foo.widgets"], "dev.harmonify.t.abc")
    assert sorted(groups) == ["group.com.foo", "group.com.foo.widgets"]
    assert len(set(groups.values())) == 2 and all(g.startswith("group.dev.harmonify.t.abc") for g in groups.values())
    asked = {"keychain-access-groups": ["$(AppIdentifierPrefix)com.foo.shared", "ABCDE12345.com.foo.other"],
             "com.apple.security.application-groups": ["group.com.foo"],
             "application-identifier": "ABCDE12345.com.foo", "aps-environment": "development"}
    got = signing.for_team(asked, TEAM, groups)
    assert got["com.apple.security.application-groups"] == [groups["group.com.foo"]]
    assert "application-identifier" not in got and got["aps-environment"] == "development"  # sign drops it


def test_prepare_renames_bundle_and_groups_and_drops_extensions(tmp_path):
    app = tmp_path / "Foo.app"
    (app / "PlugIns/Share.appex").mkdir(parents=True)
    (app / "Watch/FooWatch.app").mkdir(parents=True)
    (app / "Frameworks/Kit.framework").mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.foo", "AppGroup": "group.com.foo",
                                                     "Other": "group.com.foo.unrelated", "Nested": ["group.com.foo"]}))
    removed = signing.prepare(app, "dev.harmonify.t.abc", {"group.com.foo": "group.dev.harmonify.t.abc.1"})
    assert sorted(removed) == ["FooWatch", "Share"]
    assert not (app / "PlugIns").exists() and not (app / "Watch").exists() and (app / "Frameworks/Kit.framework").is_dir()
    info = plistlib.loads((app / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "dev.harmonify.t.abc"
    assert info["AppGroup"] == "group.dev.harmonify.t.abc.1" and info["Nested"] == ["group.dev.harmonify.t.abc.1"]
    assert info["Other"] == "group.com.foo.unrelated"
    assert info["UIFileSharingEnabled"] is True and info["LSSupportsOpeningDocumentsInPlace"] is True


@pytest.mark.skipif(sys.platform == "win32", reason="iOS apps are signed on a Mac")
@pytest.mark.parametrize("link", ["Info.plist", "Frameworks/tool.dylib", "Frameworks/Kit.framework"])
def test_prepare_refuses_an_app_with_a_link_out_of_it(tmp_path, link):
    """An app with a link out of it is refused before anything is written or signed."""
    app, outside = tmp_path / "Foo.app", tmp_path / "outside.plist"
    (app / "Frameworks").mkdir(parents=True)
    outside.write_bytes(before := plistlib.dumps({"CFBundleIdentifier": "com.foo"}))
    (app / "Info.plist").write_bytes(before)
    (app / link).unlink(missing_ok=True)
    (app / link).symlink_to(outside)
    with pytest.raises(config.ConfigError):
        signing.prepare(app, "dev.harmonify.t.abc", {})
    assert outside.read_bytes() == before


@pytest.mark.skipif(sys.platform == "win32", reason="iOS apps are signed on a Mac")
def test_sign_keeps_what_the_profile_allows(tools, tmp_path):
    """Signing keeps only what the profile allows; the keychain is the app's own group, never the real app's logins."""
    app = tmp_path / "Foo.app"
    (app / "Frameworks/Kit.framework").mkdir(parents=True)
    (app / "Frameworks/libz.dylib").write_bytes(b"")
    (app / "PlugIns/Runner.xctest/Frameworks/Lib.framework").mkdir(parents=True)  # WebDriverAgent's runner
    profile = _profile(tmp_path / "p.mobileprovision", groups=["group.dev.harmonify.t.abc.1"])
    (outside := tmp_path / "outside").write_bytes(b"kept")
    (app / "embedded.mobileprovision").symlink_to(outside)  # a build-fix build's link: replaced, never followed
    asked = {"keychain-access-groups": [f"{TEAM}.com.foo.shared", f"{TEAM}.com.foo.other", "OTHERTEAM1.x"],
             "com.apple.security.application-groups": ["group.dev.harmonify.t.abc.1"], "aps-environment": "development"}
    signed = signing.sign(app, profile, "dev.harmonify.t.abc", asked)
    assert tools.signed["keychain-access-groups"] == [f"{TEAM}.dev.harmonify.t.abc"]
    assert tools.signed["com.apple.security.application-groups"] == ["group.dev.harmonify.t.abc.1"]
    assert tools.signed["application-identifier"] == f"{TEAM}.dev.harmonify.t.abc"
    assert "aps-environment" not in tools.signed
    assert signed.dropped == ["keychain-access-groups", "aps-environment"]  # both named in the report as left out
    assert (app / "embedded.mobileprovision").read_bytes() == profile.read_bytes() and outside.read_bytes() == b"kept"
    order = [Path(c[-1]).name for c in tools.calls if c[0] == "/usr/bin/codesign" and "--verify" not in c]
    assert order[-1] == "Foo.app" and set(order[:-1]) == {"Kit.framework", "libz.dylib", "Lib.framework",
                                                          "Runner.xctest"}  # the app last
    assert order.index("Lib.framework") < order.index("Runner.xctest")  # innermost first


def test_sign_without_the_profiles_certificate_says_so(tools, tmp_path, monkeypatch):
    profile = _profile(tmp_path / "p.mobileprovision")
    tools_call = tools.__call__

    def no_identity(argv, **kw):
        if argv[:2] == ["/usr/bin/security", "find-identity"]:
            return subprocess.CompletedProcess(argv, 0, "     0 valid identities found\n", "")
        return tools_call(argv, **kw)

    monkeypatch.setattr(signing.subprocess, "run", no_identity)
    with pytest.raises(config.ConfigError) as e:
        signing.sign(tmp_path / "Foo.app", profile, "dev.harmonify.t.abc", {})
    assert e.value.key == "ios_sign.no_identity.macos"


@pytest.mark.parametrize(("days", "devices", "groups", "fetched"), [
    (2, (PHONE,), ("group.dev.harmonify.t.abc.1",), False),  # good for two more days: kept
    (0.5, (PHONE,), ("group.dev.harmonify.t.abc.1",), True),  # under a day left: a run may outlast it
    (6, ("00008110-001234567890801E",), ("group.dev.harmonify.t.abc.1",), True),  # made for another phone
    (6, (PHONE,), (), True),  # made before the app asked for its App Group
])
def test_profile_is_reused_only_while_it_fits(tools, tmp_path, days, devices, groups, fetched):
    bundle = "dev.harmonify.t.abc"
    cache = config.private_dir(config.config_dir() / "ios-profiles", own=True)
    cached = _profile(cache / f"{bundle}.mobileprovision", days=days, devices=devices, groups=groups)
    old = cached.read_bytes()
    _profile(tools.fetched, groups=["group.dev.harmonify.t.abc.1"])
    want = {"com.apple.security.application-groups": ["group.dev.harmonify.t.abc.1"]}
    got = signing.profile(TEAM, bundle, want, PHONE)
    assert got == cached and (got.read_bytes() != old) == fetched
    assert any(c[0] == "/usr/bin/xcodebuild" for c in tools.calls) == fetched


@pytest.mark.parametrize("said, key", [
    ('error: No Accounts: Add a new account in Accounts settings. (in target "Stub")', "ios_sign.no_accounts.macos"),
    # a free team: each new bundle ID harmonify signs costs one
    ('error: Failed Registering Bundle Identifier: Your maximum App ID limit has been reached. You may create up to 10 '
     'App IDs every 7 days. (in target "Stub")', "ios_sign.app_id_limit.macos")])
def test_fetch_profile_failures_xcode_names_say_what_to_do(tools, said, key):
    tools.xcodebuild_out = said + "\n** BUILD FAILED **"
    with pytest.raises(config.ConfigError) as e:
        signing.fetch_profile(TEAM, "dev.harmonify.t.abc", {}, PHONE)
    assert e.value.key == key
