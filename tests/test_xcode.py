import json
from pathlib import Path

import pytest

from harmonify.toolchain import xcode

DEV = "/Applications/Xcode.app/Contents/Developer"


def _runs(monkeypatch, out):
    """xcode's tool runs answered by argv's last two words (the DEVELOPER_DIR it ran with recorded)."""
    seen = []

    def run(*argv, developer="", timeout=10):
        seen.append((argv, developer))
        return out.get(" ".join(Path(a).name for a in argv[-2:]), "")

    monkeypatch.setattr(xcode, "_run", run)
    return seen


def test_installed_reads_the_selected_xcode(monkeypatch, tmp_path):
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    seen = _runs(monkeypatch, {"xcode-select -p": DEV + "\n", "xcodebuild -version": "Xcode 26.3\nBuild version 17C529\n"})
    assert xcode.installed() == xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26, "17C529")
    assert seen[-1][1] == DEV  # asked of that Xcode, whatever the shell's DEVELOPER_DIR


def test_installed_finds_xcode_beside_the_command_line_tools(monkeypatch, tmp_path):
    """xcode-select left at the Command Line Tools (their install does that): an Xcode in Applications is used."""
    (tmp_path / "Xcode-16.4.app/Contents/Developer").mkdir(parents=True)
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    _runs(monkeypatch, {"xcode-select -p": "/Library/Developer/CommandLineTools\n",
                        "xcodebuild -version": "Xcode 16.4\nBuild version 16F6\n"})
    assert xcode.installed() == xcode.Xcode(tmp_path / "Xcode-16.4.app", "16.4", 16, "16F6")


def test_installed_without_a_build_line_has_no_build(monkeypatch, tmp_path):
    """The build number keys WebDriverAgent's build; an answer without its line gives "", never a guess."""
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    _runs(monkeypatch, {"xcode-select -p": DEV + "\n", "xcodebuild -version": "Xcode 26.3\n"})
    assert xcode.installed().build == ""


def test_installed_none_without_xcode_or_before_its_licence(monkeypatch, tmp_path):
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    _runs(monkeypatch, {"xcode-select -p": "/Library/Developer/CommandLineTools\n"})
    assert xcode.installed() is None
    _runs(monkeypatch, {"xcode-select -p": DEV + "\n"})  # xcodebuild refuses until the licence is accepted
    xcode.forget()
    assert xcode.installed() is None


def test_xcode_16_and_newer_supported():
    assert [xcode.supported(xcode.Xcode(Path("/X"), f"{m}.0", m)) for m in (15, 16, 26, 31)] == [False, True, True, True]


def _rt(version, *phones, available=True, kind="iOS"):
    return {"identifier": f"com.apple.CoreSimulator.SimRuntime.{kind}-{version.replace('.', '-')}", "version": version,
            "name": f"{kind} {version}", "isAvailable": available,
            "supportedDeviceTypes": [{"name": p, "productFamily": "iPad" if p.startswith("iPad") else "iPhone"}
                                     for p in phones]}


IOS26 = _rt("26.3.1", "iPhone 17 Pro", "iPhone Air", "iPhone 17", "iPhone 16e", "iPad Air 11-inch (M3)")
IOS18 = _rt("18.6", "iPhone 16 Pro", "iPhone 16", "iPhone SE (3rd generation)")


def test_runtimes_parse_available_ios_only_newest_first(monkeypatch):
    listing = json.dumps({"runtimes": [IOS18, _rt("17.5", "iPhone 15", available=False), _rt("11.0", kind="watchOS"),
                                       IOS26]})
    _runs(monkeypatch, {"runtimes -j": listing})
    got = xcode.runtimes(xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26))
    assert [(r.name, r.version) for r in got] == [("iOS 26.3.1", (26, 3, 1)), ("iOS 18.6", (18, 6))]
    assert got[0].iphones == ("iPhone 17 Pro", "iPhone Air", "iPhone 17", "iPhone 16e")
    _runs(monkeypatch, {"runtimes -j": json.dumps({"runtimes": []})})
    assert xcode.runtimes(xcode.Xcode(Path("/X"), "26.3", 26)) == []


@pytest.mark.parametrize("out", ["", "not json", json.dumps({"other": 1})])
def test_runtimes_none_when_simctl_cant_answer(monkeypatch, out):
    """simctl failed, timed out or said nothing readable: None ("couldn't ask"), never "no runtimes"."""
    _runs(monkeypatch, {"runtimes -j": out})
    assert xcode.runtimes(xcode.Xcode(Path("/X"), "26.3", 26)) is None
    assert xcode.choices(None) == []


def _runtime(raw):
    return xcode.Runtime(raw["identifier"], raw["name"], xcode._version(raw["version"]),
                         tuple(d["name"] for d in raw["supportedDeviceTypes"] if d["productFamily"] == "iPhone"))


def _best(found, at_least=()):
    ranked = xcode.choices(found, at_least)
    return (ranked[0][0].identifier, ranked[0][1]) if ranked else None


LAB = Path(__file__).parent / "fixtures/ios/simctl-runtimes-xcode-27.2.json"  # a real Mac's simctl, Xcode 27.2


def test_choice_on_a_device_only_runtime_tied_and_listed_first(monkeypatch):
    """A device-only runtime listed first and tied with the general one loses: its two-screen Duo comes last."""
    _runs(monkeypatch, {"runtimes -j": LAB.read_text()})
    found = xcode.runtimes(xcode.Xcode(Path("/Applications/Xcode.app"), "27.2", 27))
    assert [(r.identifier.rsplit(".", 1)[1], r.general) for r in found] == [("iOS-27-2-iPhone19-4", False),
                                                                             ("iOS-27-2", True)]
    ranked = xcode.choices(found, (17, 0))
    assert ranked[0] == (found[1], "iPhone 17") and ranked[-1] == (found[0], "iPhone Duo")
    assert [m for _, m in ranked[:7]] == [f"iPhone {n}" for n in range(17, 10, -1)]  # the plain ones, the fallbacks
    assert ranked[7][1] == "iPhone 18 Pro"  # then the variants, the newest first
    assert xcode.choices(list(reversed(found)), (17, 0)) == ranked  # whatever simctl's order


def test_choice_the_newest_general_runtime_then_the_plain_iphone():
    assert _best([_runtime(IOS26), _runtime(IOS18)]) == (IOS26["identifier"], "iPhone 17")
    assert _best([_runtime(IOS18)]) == (IOS18["identifier"], "iPhone 16")
    odd = xcode.Runtime("com.apple.CoreSimulator.SimRuntime.iOS-99-0", "iOS 99", (99,), ("iPhone Ultra",))
    assert _best([odd]) == (odd.identifier, "iPhone Ultra")  # no plain "iPhone N": its first iPhone
    assert _best([]) is None and xcode.choices(None) == []
    longer = xcode.Runtime("com.apple.CoreSimulator.SimRuntime.iOS-26-3-1", "iOS 26.3.1", (26, 3, 1), ("iPhone 17",))
    shorter = xcode.Runtime("com.apple.CoreSimulator.SimRuntime.iOS-26-3", "iOS 26.3", (26, 3), ("iPhone 17",))
    assert _best([shorter, longer])[0] == longer.identifier  # 26.3.1 is newer than 26.3


def test_choice_respects_the_deployment_target():
    both = [_runtime(IOS26), _runtime(IOS18)]
    assert _best(both, (18, 0))[0] == IOS26["identifier"]
    assert _best([_runtime(IOS18)], (19,)) is None
    assert _best([_runtime(IOS18)], (18, 6))[0] == IOS18["identifier"]


def test_choice_takes_a_device_only_runtime_when_only_it_is_new_enough():
    duo = xcode.Runtime("com.apple.CoreSimulator.SimRuntime.iOS-27-2-iPhone19-4", "iOS 27.2", (27, 2), ("iPhone Duo",))
    assert not duo.general and _runtime(IOS26) and xcode.Runtime(IOS26["identifier"], "", (26,), ()).general
    assert _best([_runtime(IOS26), duo], (27, 0)) == (duo.identifier, "iPhone Duo")
    assert _best([_runtime(IOS26), duo], (26, 0)) == (IOS26["identifier"], "iPhone 17")


@pytest.mark.posix  # a faked macOS: DEVELOPER_DIR is a macOS path
def test_download_output_goes_nowhere(monkeypatch, tmp_path):
    """xcodebuild's download progress goes nowhere, so no unread pipe fills; its errors go to the file given."""
    import subprocess
    seen = {}
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **k: seen.update(k) or "proc")
    with open(tmp_path / "err", "w+b") as err:
        assert xcode.download(xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26), err) == "proc"
    assert seen["stdout"] is subprocess.DEVNULL and seen["stderr"] is err
    assert seen["env"]["DEVELOPER_DIR"] == DEV


def test_found_tells_an_xcode_that_doesnt_answer_from_none(monkeypatch, tmp_path):
    """Installed but never opened (its licence not accepted): xcodebuild refuses, yet the app is there."""
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    _runs(monkeypatch, {"xcode-select -p": "/Library/Developer/CommandLineTools\n"})
    assert not xcode.found()
    (tmp_path / "Xcode.app/Contents/Developer").mkdir(parents=True)
    assert xcode.installed() is None and xcode.found()


def test_no_test_reaches_this_macs_xcode():
    """conftest's isolate: neither the real xcodebuild nor the real Applications folder."""
    assert xcode._run("/usr/bin/xcode-select", "-p") == "" and xcode.installed() is None and not xcode.found()


def test_installed_and_runtimes_run_their_tool_once_until_forgotten(monkeypatch, tmp_path):
    """One migrate start asks doctor, setup and the build: xcodebuild and simctl run once for all of them."""
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    seen = _runs(monkeypatch, {"xcode-select -p": DEV + "\n", "xcodebuild -version": "Xcode 26.3\n",
                               "runtimes -j": json.dumps({"runtimes": [IOS26]})})
    x = xcode.installed()
    assert xcode.installed() == x and xcode.runtimes(x) == xcode.runtimes(x)
    assert len(seen) == 3  # xcode-select, xcodebuild, simctl: once each
    xcode.forget()
    xcode.installed()
    assert len(seen) == 5


def test_checks_side_by_side_share_one_run(monkeypatch, tmp_path):
    """doctor runs its checks in threads: the Xcode and Simulator lines asking at once still run xcodebuild once."""
    import threading
    import time
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path)
    runs = []

    def run(*argv, developer="", timeout=10):
        if argv[-1] == "-version":
            runs.append(1)
            time.sleep(0.2)  # a second or more for real
            return "Xcode 26.3\n"
        return DEV + "\n"

    monkeypatch.setattr(xcode, "_run", run)
    threads = [threading.Thread(target=xcode.installed) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(runs) == 1


def test_downloaded_toolchains_are_named_by_xcode_outside_any_box_and_kept_while_mounted(monkeypatch, tmp_path):
    """xcodebuild names its downloaded Metal toolchain outside any box, once per Xcode, until its folder is gone."""
    import plistlib
    import shutil
    mount = tmp_path / "mnt-1"
    (mount / "Metal.xctoolchain").mkdir(parents=True)
    (mount / "Metal.xctoolchain/ToolchainInfo.plist").write_bytes(plistlib.dumps({"Identifier": "metal.1"}))
    said = {"status": "installed", "toolchainIdentifier": "metal.1", "toolchainSearchPath": str(mount)}
    seen = _runs(monkeypatch, {"metalToolchain -json": json.dumps(said)})
    assert xcode.downloaded_toolchains(DEV) == (("metal.1", str(mount)),) == xcode.downloaded_toolchains(DEV)
    assert len(seen) == 1 and seen[0][1] == DEV  # asked once, with that Xcode
    shutil.rmtree(mount)
    assert xcode.downloaded_toolchains(DEV) == () == xcode.downloaded_toolchains(DEV) and len(seen) == 2
    (mount / "Metal.xctoolchain").mkdir(parents=True)
    (mount / "Metal.xctoolchain/ToolchainInfo.plist").write_bytes(plistlib.dumps({"Identifier": "metal.2"}))
    for out in ("", "{", "[1]", json.dumps(said | {"status": "notInstalled"}), json.dumps(said)):  # metal.1 isn't there
        xcode.forget()
        _runs(monkeypatch, {"metalToolchain -json": out})
        assert xcode.downloaded_toolchains(DEV) == (), out
    (tmp_path / "Metal.xctoolchain").mkdir()  # a toolchain beside the home: the folder named would hold the home
    (tmp_path / "Metal.xctoolchain/ToolchainInfo.plist").write_bytes(plistlib.dumps({"Identifier": "metal.3"}))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    xcode.forget()
    _runs(monkeypatch, {"metalToolchain -json": json.dumps(said | {"toolchainIdentifier": "metal.3",
                                                                   "toolchainSearchPath": str(tmp_path)})})
    assert xcode.downloaded_toolchains(DEV) == ()
