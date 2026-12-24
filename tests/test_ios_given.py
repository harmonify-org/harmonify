import os
import plistlib
import shutil
import stat
import struct
import sys
import zipfile

import pytest

from harmonify import config
from harmonify.ios import given


def macho(cryptid=None, fat=False):
    """An arm64 executable's header: an LC_ENCRYPTION_INFO_64 with `cryptid` when given; inside a fat file."""
    cmds = struct.pack("<IIIIII", 0x2C, 24, 0x4000, 0x1000, cryptid, 0) if cryptid is not None else b""
    thin = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1 if cmds else 0, len(cmds), 0, 0) + cmds
    if not fat:
        return thin
    return struct.pack(">II", 0xCAFEBABE, 1) + struct.pack(">iiIII", 0x0100000C, 0, 4096, len(thin), 14) \
        + b"\0" * (4096 - 28) + thin


def ios_app(folder, bundle="com.niazoff.Weather", platform="iphonesimulator", family=(1,), cryptid=None):
    """Weather.app as Xcode builds it: its Info.plist, an executable, and a framework reached by a link."""
    app = folder / "Weather.app"
    (app / "Frameworks/Kit.framework/Versions/A").mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bundle, "CFBundleExecutable": "Weather",
                                                     "DTPlatformName": platform, "UIDeviceFamily": list(family)},
                                                    fmt=plistlib.FMT_BINARY))
    (app / "Weather").write_bytes(macho(cryptid, fat=platform == "iphoneos"))
    (app / "Weather").chmod(0o755)
    (app / "Frameworks/Kit.framework/Versions/A/Kit").write_bytes(macho())
    os.symlink("Versions/A/Kit", app / "Frameworks/Kit.framework/Kit")
    return app


def zipped(app, dest, prefix=""):
    """`app` zipped as Finder or Xcode's export does: modes and links in the external attributes."""
    with zipfile.ZipFile(dest, "w") as z:
        for p in sorted([app, *app.rglob("*")]):
            name = prefix + p.relative_to(app.parent).as_posix()
            mode = os.lstat(p).st_mode
            info = zipfile.ZipInfo(name + ("/" if stat.S_ISDIR(mode) else ""))
            info.external_attr = mode << 16
            z.writestr(info, os.readlink(p) if p.is_symlink() else b"" if p.is_dir() else p.read_bytes())
    return dest


def archived(app, dest):
    """`app` in an Xcode archive, as Product > Archive keeps it: Products/Applications/<App>.app beside the archive's
    own Info.plist."""
    (dest / "Products/Applications").mkdir(parents=True)
    (dest / "Info.plist").write_bytes(plistlib.dumps({"ArchiveVersion": 2, "ApplicationProperties": {
        "ApplicationPath": f"Applications/{app.name}", "CFBundleIdentifier": "com.niazoff.Weather"}}))
    shutil.copytree(app, dest / "Products/Applications" / app.name, symlinks=True)
    return dest


def test_reads_each_kind_of_app_without_unpacking(tmp_path):
    app = ios_app(tmp_path / "build", platform="iphoneos")
    for path in (app, zipped(app, tmp_path / "Weather.zip"), zipped(app, tmp_path / "Weather.ipa", "Payload/")):
        assert given.kind(path) == "ios"
        assert given.read(path) == given.App("com.niazoff.Weather", "iphoneos", True, False)
    assert given.kind(tmp_path / "Weather.ipa") == "ios"
    (tmp_path / "notes.zip").write_bytes(zipped(app, tmp_path / "x.zip").read_bytes()[:10])
    assert given.kind(tmp_path / "notes.zip") == "" and given.kind(tmp_path / "build") == ""


def test_an_app_store_download_is_refused(tmp_path):
    for fat in (False, True):
        app = ios_app(tmp_path / str(fat), platform="iphoneos", cryptid=1)
        (app / "Weather").write_bytes(macho(1, fat))
        assert given.read(app).encrypted
        with pytest.raises(config.ConfigError) as e:
            given.check(given.read(app))
        assert e.value.key == "migrate.ios_app_encrypted"
    assert not given.read(ios_app(tmp_path / "dev", platform="iphoneos", cryptid=0)).encrypted


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_keep_unpacks_with_modes_and_links(tmp_path, monkeypatch):
    monkeypatch.setattr(given, "entitlements", lambda app: {"aps-environment": "development"})
    app = ios_app(tmp_path / "build", platform="iphoneos")
    data = tmp_path / "data"
    (data / "records").mkdir(parents=True)
    for src in (app, zipped(app, tmp_path / "Weather.ipa", "Payload/")):
        given.keep(src, data)
        kept = data / "records/original-app.app"
        assert os.stat(kept / "Weather").st_mode & 0o111  # the executable runs
        assert os.readlink(kept / "Frameworks/Kit.framework/Kit") == "Versions/A/Kit"
        assert plistlib.loads((data / "records/original-entitlements.plist").read_bytes()) == {
            "aps-environment": "development"}
        assert sorted(p.name for p in (data / "records").iterdir()) == ["original-app.app",
                                                                        "original-entitlements.plist"]
    with zipfile.ZipFile(bad := tmp_path / "bad.ipa", "w") as z:  # a link out of the app
        z.writestr("Payload/Weather.app/Info.plist", b"")
        info = zipfile.ZipInfo("Payload/Weather.app/out")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "../../../../etc")
    with pytest.raises(config.ConfigError) as e:
        given.keep(bad, data)
    assert e.value.key == "migrate.zip_unsafe" and (data / "records/original-app.app/Weather").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_keep_keeps_what_the_app_asks_for_not_what_its_profile_added(tmp_path, monkeypatch):
    """A team-signed .ipa's signature holds its profile's keys too: harmonify's own profile decides those, so only
    the capabilities the app asks for are kept (a push app's environment, as an Xcode project names it)."""
    monkeypatch.setattr(given, "entitlements", lambda app: {
        "application-identifier": "ABCDE12345.com.niazoff.Weather", "com.apple.developer.team-identifier": "ABCDE12345",
        "get-task-allow": False, "beta-reports-active": True, "aps-environment": "production",
        "keychain-access-groups": ["ABCDE12345.com.niazoff.Weather", "ABCDE12345.shared"],
        "com.apple.security.application-groups": ["group.com.niazoff.Weather"]})
    data = tmp_path / "data"
    (data / "records").mkdir(parents=True)
    given.keep(ios_app(tmp_path / "build", platform="iphoneos"), data)
    assert plistlib.loads((data / "records/original-entitlements.plist").read_bytes()) == {
        "aps-environment": "development", "keychain-access-groups": ["ABCDE12345.shared"],
        "com.apple.security.application-groups": ["group.com.niazoff.Weather"]}


@pytest.mark.skipif(sys.platform == "win32", reason="ios.build's .app copy is POSIX only, as xcodebuild is macOS's")
def test_a_damaged_app_is_not_an_ios_app(tmp_path):
    app = ios_app(tmp_path / "xml")
    (app / "Info.plist").write_bytes(b"<?xml version='1.0'?><plist>")
    with pytest.raises(ValueError):
        given.read(app)
    good = zipped(ios_app(tmp_path / "zip"), tmp_path / "Weather.zip")
    raw = good.read_bytes()
    with zipfile.ZipFile(good) as z:
        at = z.getinfo("Weather.app/Weather").header_offset + 30 + len("Weather.app/Weather") + 8
    (bad := tmp_path / "bad.zip").write_bytes(raw[:at] + bytes([raw[at] ^ 0xFF]) + raw[at + 1:])  # its CRC fails
    data = tmp_path / "data"
    (data / "records").mkdir(parents=True)
    with pytest.raises(config.ConfigError) as e:
        given.keep(bad, data)
    assert e.value.key == "migrate.ios_app_bad"
