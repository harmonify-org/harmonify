import hashlib
import os
import sys
import xml.etree.ElementTree as ET

import pytest

from harmonify import config, toolchain
from harmonify.toolchain import android_sdk

from test_toolchain import no_proxy, server, zipbytes  # noqa: F401  (no_proxy is a fixture)

EXE = ".exe" if sys.platform == "win32" else ""  # the program harmonify runs from the package (paths.required)
LICENCE = "Terms and Conditions\n\nThis is the Android Software Development Kit License Agreement."


def index_xml(packages, licence=LICENCE):
    """A small index file in Google's format: `packages` is [(path, revision, channel, [(os, arch, url, body)])], each
    with its type-details and display-name XML as a fifth item when given."""
    out = ['<?xml version="1.0"?>\n<sdk:sdk-repository xmlns:sdk="http://schemas.android.com/sdk/android/repo/'
           'repository2/03" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
           f'<license id="android-sdk-license" type="text">{licence}</license>',
           '<channel id="channel-0">stable</channel><channel id="channel-2">dev</channel>']
    for path, revision, channel, archives, *details in packages:
        major, *rest = revision.split(".")
        rev = f"<major>{major}</major>" + "".join(f"<{n}>{v}</{n}>" for n, v in zip(("minor", "micro"), rest))
        arch = "".join(
            f"<archive><complete><size>{len(body)}</size><checksum type=\"sha1\">{hashlib.sha1(body).hexdigest()}"
            f"</checksum><url>{url}</url></complete>" + (f"<host-os>{os_}</host-os>" if os_ else "")
            + (f"<host-arch>{a}</host-arch>" if a else "") + "</archive>" for os_, a, url, body in archives)
        out.append(f'<remotePackage path="{path}">{"".join(details)}<revision>{rev}</revision>'
                   '<uses-license ref="android-sdk-license"/>'
                   f'<channelRef ref="{channel}"/><archives>{arch}</archives></remotePackage>')
    return ("\n".join(out) + "</sdk:sdk-repository>").encode()


def test_index_reads_googles_format(monkeypatch):
    """The index gives each package's newest stable archive for this OS; a bad address refuses only that package."""
    monkeypatch.setattr(android_sdk.host, "native_cpu", lambda: "x86_64")  # the fixture's picks are x64 Linux and Windows
    base = "https://dl.google.com/android/repository/"
    data = index_xml([
        ("emulator", "37.3.5", "channel-2", [("linux", "x64", "emulator-linux-new.zip", b"dev")]),
        ("emulator", "37.2.12", "channel-0", [("linux", "x64", "emulator-linux.zip", b"l"),
                                              ("linux", "aarch64", "emulator-linux-arm.zip", b"arm"),
                                              ("windows", "x64", "emulator-windows.zip", b"win")]),
        ("emulator", "36.1.0", "channel-0", [("linux", "x64", "emulator-old.zip", b"old")]),
        (android_sdk.IMAGE, "7", "channel-0", [("", "", "x86_64-36_r07.zip", b"img")]),
    ])
    found = android_sdk.parse(data, base + "repository2-3.xml")
    emu = found["emulator"]
    assert emu.revision == "37.2.12" and emu.licence == android_sdk.Licence("android-sdk-license", LICENCE)
    assert emu.archives["linux"] == android_sdk.Archive(base + "emulator-linux.zip", 1, hashlib.sha1(b"l").hexdigest())
    monkeypatch.setattr(android_sdk, "_index", found)
    monkeypatch.setattr(sys, "platform", "win32")
    assert android_sdk._remote("emulator")[1].url == base + "emulator-windows.zip"
    assert android_sdk._remote(android_sdk.IMAGE)[1].url == base + "x86_64-36_r07.zip"  # one archive for every OS
    for bad in ("https://evil.example/x.zip", "http://dl.google.com/x.zip", "../../x.zip", "a/../../x.zip",
                "/android/x.zip", "%2e%2e/x.zip"):  # refuses that package only, an older good entry included
        found = android_sdk.parse(index_xml([("emulator", "2", "channel-0", [("linux", "", bad, b"x")]),
                                             ("emulator", "1", "channel-0", [("linux", "", "ok.zip", b"x")]),
                                             (android_sdk.IMAGE, "7", "channel-0", [("", "", "img.zip", b"i")])]),
                                  base + "repository2-3.xml")
        monkeypatch.setattr(android_sdk, "_index", found)
        with pytest.raises(android_sdk.NotOffered, match="can't use the entry"):
            android_sdk._remote("emulator")
        assert android_sdk._remote(android_sdk.IMAGE)[1].url == base + "img.zip"
    odd = android_sdk.parse(data.replace(b"android-sdk-license", b"../x y"), base + "repository2-3.xml")
    assert odd["emulator"] == "emulator: licence name refused"
    # a minor-level platform AGP can't use without a package.xml we can't write: refused once, never a reinstall loop
    bare = android_sdk.parse(index_xml([("platforms;android-37.0", "2", "channel-0", [("", "", "p.zip", b"p")]),
                                        ("platforms;android-36", "2", "channel-0", [("", "", "q.zip", b"q")])]),
                             base + "repository2-3.xml")
    assert isinstance(bare["platforms;android-37.0"], str) and bare["platforms;android-36"].path == "platforms;android-36"
    # such a part only the build needs leaves the migration to go on (the build falls back), never ends step 6b
    monkeypatch.setattr(android_sdk, "_index", bare)
    monkeypatch.setattr(android_sdk, "device_parts", lambda kind: [])
    monkeypatch.setattr(android_sdk, "missing", lambda paths: list(paths))
    for gone in ("platforms;android-37.0", "ndk;99.0.1"):  # refused, and not listed at all
        also = [gone, "platforms;android-36"]  # nothing asked for the build's other parts: step 3 falls back first
        assert android_sdk.prepare("phone", ask=lambda q: True, ask_licence=lambda lic: pytest.fail(lic.id),
                                   also=also) is None
        assert android_sdk.ask_size(also, ask=lambda q: pytest.fail(q)) == toolchain.size(0)  # 6b's other call
    # the index itself unreachable still stops step 6b
    monkeypatch.setattr(android_sdk, "_index", {})
    monkeypatch.setattr(toolchain, "get", lambda *a, **k: (_ for _ in ()).throw(
        config.ConfigError.keyed("download.failed", what="index", why="offline")))
    assert android_sdk.ask_size((), ask=lambda q: True) == toolchain.size(0)  # nothing missing: no index fetched
    assert android_sdk.prepare("phone", ask=lambda q: True, ask_licence=lambda lic: True, also=()) is None
    with pytest.raises(config.ConfigError) as down:
        android_sdk.ask_size(also, ask=lambda q: True)
    assert not isinstance(down.value, android_sdk.NotOffered)  # a download that failed, never "not offered"


@pytest.fixture
def google(no_proxy, monkeypatch):  # noqa: F811
    """Google's two index files and the packages' archives on the local server; yields (routes, hits)."""
    exe = zipbytes([("emulator/emulator" + EXE, "file", b"#!/bin/sh\n", 0o755),
                    ("emulator/source.properties", "file", b"Pkg.Revision=37.2.12\n", 0o644)])
    image = zipbytes([("x86_64/system.img", "file", b"img", 0o644), ("x86_64/run.sh", "file", b"#!/bin/sh\n", 0o755),
                      ("x86_64/source.properties", "file", b"Pkg.Revision=7\n", 0o644)])
    monkeypatch.setattr(android_sdk.host, "native_cpu", lambda: "x86_64")  # the index below has only x64 archives
    routes = {}
    with server(routes) as (base, hits):
        routes["/repository2-3.xml"] = (index_xml([
            ("emulator", "37.2.12", "channel-0", [(android_sdk._host_os(), "x64", "emulator.zip", exe)])]), False)
        routes["/sys-img/google_apis/sys-img2-3.xml"] = (index_xml([
            (android_sdk.IMAGE, "7", "channel-0", [("", "", "x86_64-36_r07.zip", image)])]), False)
        routes |= {"/emulator.zip": (exe, False), "/sys-img/google_apis/x86_64-36_r07.zip": (image, False)}
        monkeypatch.setattr(android_sdk, "INDEXES", (base + "/repository2-3.xml",
                                                     base + "/sys-img/google_apis/sys-img2-3.xml"))
        monkeypatch.setattr(android_sdk, "_index", {})
        yield routes, hits


def test_nothing_is_downloaded_before_the_licence(google):
    """No archive is downloaded until the licence is accepted for exactly this text (line breaks aside)."""
    routes, hits = google
    archives = lambda: [h for h in hits if h.endswith(".zip")]  # noqa: E731
    with pytest.raises(android_sdk.LicenceNeeded) as e:
        android_sdk.install(["emulator"], ask=lambda q: True)
    assert [lic.id for lic in e.value.lics] == ["android-sdk-license"] and archives() == []
    android_sdk.accept(android_sdk.Licence("android-sdk-license", LICENCE.replace("License", "Licence")))
    with pytest.raises(android_sdk.LicenceNeeded):
        android_sdk.install(["emulator"], ask=lambda q: True)
    assert archives() == [] and not os.path.exists(toolchain.tools_dir() / "android-sdk")
    android_sdk.accept(android_sdk.Licence("android-sdk-license", "  " + LICENCE.replace(" ", "\n")))  # reflowed
    assert android_sdk.licences(["emulator"]) == []
    config.update(lambda data: data.update(auto_download="off"))
    with pytest.raises(toolchain.Declined):
        android_sdk.install(["emulator"], ask=lambda q: False)
    assert archives() == []
    android_sdk.install(["emulator"], ask=lambda q: True)
    assert archives() == ["/emulator.zip"]
    assert os.access(toolchain.tools_dir() / f"android-sdk/emulator/emulator{EXE}", os.X_OK)


def test_package_lands_in_googles_layout(google):
    """A package lands in Google's layout with its exec bits; a folder without .complete isn't a package."""
    android_sdk.accept(android_sdk.Licence("android-sdk-license", LICENCE))
    own = android_sdk.own_sdk()
    (own / android_sdk.IMAGE.replace(";", "/")).mkdir(parents=True)  # a killed unpack's, no marker
    (own / android_sdk.IMAGE.replace(";", "/") / "source.properties").write_text("Pkg.Revision=7\n", encoding="utf-8")
    assert not android_sdk.has(own, android_sdk.IMAGE)
    run = {}
    android_sdk.install([android_sdk.IMAGE], ask=lambda q: True, run=run)
    home = own / android_sdk.IMAGE.replace(";", "/")
    assert android_sdk.has(own, android_sdk.IMAGE) and android_sdk.revision(own, android_sdk.IMAGE) == "7"
    assert os.access(home / "run.sh", os.X_OK) and (home / "system.img").read_bytes() == b"img"
    assert run["tools"] == [str(home)]


def test_a_platform_gets_googles_package_xml(google):
    """A platform gets the package.xml AGP needs, written from Google's index as sdkmanager does, or is reinstalled."""
    routes, _ = google
    details = ('<type-details xsi:type="sdk:platformDetailsType"><api-level>37.0</api-level><codename></codename>'
               '<extension-level>22</extension-level><base-extension>true</base-extension><layoutlib api="15"/>'
               '</type-details><display-name>Android SDK Platform 37.0</display-name>')
    plat = zipbytes([("android-37.0/android.jar", "file", b"jar", 0o644),
                     ("android-37.0/source.properties", "file", b"AndroidVersion.ApiLevel=37.0\n", 0o644)])
    routes["/repository2-3.xml"] = (index_xml([("platforms;android-37.0", "2", "channel-0",
                                                [("", "", "platform-37.0_r02.zip", plat)], details)]), False)
    routes["/platform-37.0_r02.zip"] = (plat, False)
    android_sdk.accept(android_sdk.Licence("android-sdk-license", LICENCE))
    android_sdk.install(["platforms;android-37.0"], ask=lambda q: True)
    written = android_sdk.own_sdk() / "platforms/android-37.0/package.xml"
    local = ET.parse(written).getroot().find("localPackage")
    assert local is not None and local.get("path") == "platforms;android-37.0"
    assert local.findtext("type-details/api-level") == "37.0" and local.findtext("revision/major") == "2"
    prefix, _, kind = local.find("type-details").get("{http://www.w3.org/2001/XMLSchema-instance}type").partition(":")
    assert kind == "platformDetailsType"
    assert f'xmlns:{prefix}="http://schemas.android.com/sdk/android/repo/repository2/03"' in written.read_text()
    written.unlink()  # broken for AGP without it, so not held, installed again
    assert not android_sdk.has(android_sdk.own_sdk(), "platforms;android-37.0")
    android_sdk.install(["platforms;android-37.0"], ask=lambda q: True)
    assert written.is_file() and android_sdk.has(android_sdk.own_sdk(), "platforms;android-37.0")


@pytest.mark.posix  # a faked macOS
def test_macos_an_android_sdk_with_an_intel_only_adb(tmp_path, monkeypatch):
    """macOS without Rosetta: an Android SDK with an Intel-only adb is refused and never used."""
    from harmonify.agent.hmfy import settings
    from harmonify.system import host
    from harmonify.toolchain import paths

    from test_host import X86_64, macho

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "rosetta", lambda: False)
    adb = paths.adb(sdk := tmp_path / "sdk")
    adb.parent.mkdir(parents=True)
    adb.write_bytes(macho(X86_64))
    adb.chmod(0o755)
    with pytest.raises(config.ConfigError) as e:
        config.set_value("android_sdk_dir", str(sdk))
    assert e.value.key == "intel_only.macos" and e.value.params["tool"] == adb
    monkeypatch.setenv("ANDROID_HOME", str(sdk))
    assert settings._adb_found() is None and android_sdk.PACKAGE_ADB in android_sdk.device_parts("phone")


def test_an_sdk_runs_the_emulator_only_with_its_platform_tools(tmp_path, monkeypatch):
    """The emulator never runs from an SDK without platform-tools ("Broken AVD system path"); harmonify's gets adb."""
    from harmonify import messages
    from harmonify.agent.hmfy import settings
    from harmonify.devices import emulator
    from harmonify.toolchain import paths

    monkeypatch.setattr(settings, "adb_missing", lambda: False)  # the computer's adb serves
    user = tmp_path / "Sdk"
    for p in android_sdk.PACKAGES_EMULATOR:
        android_sdk.folder(user, p).mkdir(parents=True)
        (android_sdk.folder(user, p) / "source.properties").write_text("Pkg.Revision=7\n", encoding="utf-8")
    monkeypatch.setattr(android_sdk, "user_sdk", lambda: user)
    assert not android_sdk.user_has_emulator() and emulator.emulator_sdk() == android_sdk.own_sdk()
    for p in android_sdk.PACKAGES_EMULATOR:  # harmonify's own: the emulator and its image only
        home = android_sdk.folder(android_sdk.own_sdk(), p)
        home.mkdir(parents=True)
        (home / "source.properties").write_text("Pkg.Revision=7\n", encoding="utf-8")
        version = p.replace(";", "/")
        for program in paths.required(toolchain.ANDROID_SDK, version, home):
            program.touch()
        (home / toolchain.COMPLETE).write_text(f'{{"kind": "android-sdk", "version": "{version}"}}', encoding="utf-8")
    assert emulator.image_revision() is None  # not ready: a run says to start again, never boots into the refusal
    assert android_sdk.device_parts("emulator") == [android_sdk.PACKAGE_ADB]
    lic = android_sdk.Licence("android-sdk-license", "Terms and Conditions")
    archive = android_sdk.Archive("https://dl.google.com/android/repository/x.zip", 10, "0" * 40)
    monkeypatch.setattr(android_sdk, "_index", {android_sdk.PACKAGE_ADB: android_sdk.Remote(
        android_sdk.PACKAGE_ADB, "1", lic, {"any": archive})})
    config.update(lambda data: data.update(auto_download="off"))
    asked = []
    android_sdk.ask_size([android_sdk.PACKAGE_ADB], ask=lambda q: asked.append(q) or True, kind="emulator")
    assert messages.t("android.what.emulator") in asked[0] and messages.t("android.what.phone") not in asked[0]
