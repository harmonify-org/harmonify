import struct
import time
import zipfile
from pathlib import Path

import pytest

from harmonify.android import apk

FIXTURE = Path(__file__).parent / "fixtures/minimal.apk"  # made with aapt2 link from a manifest of our own


def zipped(tmp_path, name, data):
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        if data is not None:
            z.writestr("AndroidManifest.xml", data)
        else:
            z.writestr("classes.dex", b"x")
    return p


def test_reads_the_package_and_refuses_crafted_files(tmp_path):
    assert apk.package(FIXTURE) == "org.harmonify.fixture"
    real = zipfile.ZipFile(FIXTURE).read("AndroidManifest.xml")
    pool_header, count = struct.unpack_from("<H", real, 10)[0], struct.unpack_from("<I", real, 16)[0]
    offsets = 8 + pool_header
    broken = [
        None,  # no manifest
        real[:4] + struct.pack("<I", 0) + real[8:],  # the file chunk claims size 0
        real[:8] + real[8:12] + struct.pack("<I", len(real) * 4) + real[16:],  # the string pool runs past the end
        real[:offsets] + struct.pack("<I", 1 << 30) * count + real[offsets + 4 * count:],  # strings far away
        # a package that isn't a package name: it would reach a device's shell (adb shell pm path)
        real.replace("org.harmonify.fixture".encode("utf-16-le"), "org.harmonify;fixture".encode("utf-16-le")),
    ]
    for i, data in enumerate(broken):
        crafted = zipped(tmp_path, f"b{i}.apk", data)
        crafted.read_bytes()  # before the clock: Windows' virus scan holds the first open of a new .apk for seconds
        start = time.monotonic()
        with pytest.raises(ValueError):
            apk.package(crafted)
        assert time.monotonic() - start < 1
    (tmp_path / "not.apk").write_text("hello")
    with pytest.raises(ValueError):
        apk.package(tmp_path / "not.apk")


def test_reads_what_the_app_needs_of_a_device(tmp_path):
    """An APK's minSdk, native ABIs, required features and Play billing are read (fixtures/needs.apk, from aapt2)."""
    got = apk.needs(Path(__file__).parent / "fixtures/needs.apk")
    assert got == apk.Needs(30, frozenset({"armeabi-v7a"}), ("android.hardware.nfc",), True)
    assert apk.needs(FIXTURE) == apk.Needs()  # nothing asked: any device
    with pytest.raises(ValueError):
        apk.needs(tmp_path / "missing.apk")
