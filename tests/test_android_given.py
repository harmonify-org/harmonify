import contextlib
import shutil
import zipfile
from pathlib import Path

import pytest

from harmonify import config
from harmonify.android import apk, given

FIXTURES = Path(__file__).parent / "fixtures"
BASE = (FIXTURES / "minimal.apk").read_bytes()  # org.harmonify.fixture
# its config.arm64_v8a part, with native code: made with aapt2 link from a manifest whose <manifest> sets split=
PART = (FIXTURES / "split.apk").read_bytes()


def zip_of(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def another_apps(part):
    """`part` with its manifest's package swapped for another app's of the same length."""
    with zipfile.ZipFile(FIXTURES / "split.apk") as z:
        files = {n: z.read(n) for n in z.namelist()}
    files["AndroidManifest.xml"] = files["AndroidManifest.xml"].replace(
        "org.harmonify.fixture".encode("utf-16-le"), "org.harmonify.another".encode("utf-16-le"))
    return zip_of(part, files).read_bytes()


@pytest.mark.parametrize("name, members", [
    ("App.apks", {"toc.pb": b"", "splits/base-master.apk": BASE, "splits/base-arm64_v8a.apk": PART,
                  "standalones/standalone-arm64_v8a.apk": BASE}),  # bundletool's: a whole APK for old Androids
    ("App.xapk", {"manifest.json": b"{}", "icon.png": b"", "org.harmonify.fixture.apk": BASE,
                  "config.arm64_v8a.apk": PART}),
    ("App.apkm", {"info.json": b"{}", "base.apk": BASE, "split_config.arm64_v8a.apk": PART}),
])
def test_a_split_set_is_saved_as_its_base_apk_and_its_parts(tmp_path, name, members):
    src = zip_of(tmp_path / name, members)
    assert given.read(src)[2] == "org.harmonify.fixture"
    data = tmp_path / "data"
    (data / "records").mkdir(parents=True)
    assert given.save(src, data, "records/original-app.apk", "records/parts")
    assert (data / "records/original-app.apk").read_bytes() == BASE
    parts = sorted((data / "records/parts").iterdir())
    assert [p.read_bytes() for p in parts] == [PART]
    assert apk.needs(data / "records/original-app.apk", parts).abis == {"arm64-v8a"}  # the part's native code
    assert not given.save(FIXTURES / "minimal.apk", data, "records/whole.apk", "records/none")  # an APK: no parts
    assert (data / "records/whole.apk").read_bytes() == BASE and not (data / "records/none").exists()


def test_a_bundletool_set_is_read_as_its_variant_for_the_oldest_android_and_its_install_time_assets():
    # bundletool build-apks of an App Bundle with native code and two asset packs, one installed with the app, one
    # fetched later: the app for Android 5, 6 and 13 (files _2, _3), each variant a base and its parts. Any one runs on
    # the newer Androids, and install-multiple takes a part only once
    assert given.read(FIXTURES / "bundletool.apks") == (
        "splits/base-master.apk", ["asset-slices/installtime-master.apk", "splits/base-arm64_v8a.apk"],
        "org.harmonify.fixture")


def test_a_set_too_large_for_the_disk_is_refused_before_a_byte_is_written(tmp_path, monkeypatch):
    src = zip_of(tmp_path / "App.xapk", {"base.apk": BASE, "config.arm64_v8a.apk": PART})
    data = tmp_path / "data"
    (data / "records").mkdir(parents=True)
    monkeypatch.setattr(given.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**6, 10**6, len(BASE)))
    with pytest.raises(config.ConfigError) as e:
        given.save(src, data, "records/original-app.apk", "records/parts")
    assert e.value.key == "migrate.copy_space" and list((data / "records").iterdir()) == []


@pytest.mark.parametrize("old, new", [("set", "other set"), ("set", "apk"), ("apk", "set")])
def test_a_save_stopped_at_any_rename_leaves_one_whole_app_or_none(tmp_path, monkeypatch, old, new):
    """A saved original replaced with --app, stopped at each rename (refused there; a kill leaves the same names, and
    temp copies the next start deletes): the old app or the new one whole, or none saved. Never a base APK without
    its parts or beside another's, whose install would count as the original's."""
    from harmonify.migration import agent_loop, layout
    from harmonify.system import files

    apps = {"set": FIXTURES / "bundletool.apks", "apk": FIXTURES / "needs.apk",
            "other set": zip_of(tmp_path / "Other.apks", {"base.apk": BASE, "split_config.arm64_v8a.apk": PART})}
    real = files.rename_beneath

    def saved(name, app):
        m = layout.Migration(tmp_path / name)
        m.records.mkdir(parents=True)
        layout.write_record(m, {"format": 2})
        agent_loop.save_apk(m, app)
        return m

    def kept(m):
        base = m.records / agent_loop.ORIGINAL_APK
        return base.read_bytes() if base.is_file() else None, [p.read_bytes() for p in agent_loop.original_parts(m)]

    before, after = kept(saved("old", apps[old])), kept(saved("new", apps[new]))
    for stop in range(10):
        m, renames = saved(f"M{stop}", apps[old]), []

        def refused(*a):
            renames.append(a)
            if len(renames) > stop:
                raise PermissionError(13, "held open")
            return real(*a)

        monkeypatch.setattr(files, "rename_beneath", refused)
        with contextlib.suppress(config.ConfigError):
            agent_loop.save_apk(m, apps[new])
        monkeypatch.setattr(files, "rename_beneath", real)
        agent_loop._sweep_apk_copies(m)
        left = kept(m)
        assert left in (before, after) or left[0] is None, (stop, left[0] == before[0], len(left[1]))
        if len(renames) <= stop:  # none refused: saved
            break
    assert left == after and stop >= 3 and list(m.records.glob("original-app-tmp-*")) == []


def test_an_app_bundles_app_id_is_read_from_its_protobuf_manifest(tmp_path):
    # made with aapt2 link --proto-format and bundletool build-bundle from a manifest of our own
    assert given.bundle(FIXTURES / "minimal.aab") and given.app_id(FIXTURES / "minimal.aab") == "org.harmonify.fixture"
    with zipfile.ZipFile(FIXTURES / "minimal.aab") as z:
        files = {n: z.read(n) for n in z.namelist()}
    manifest = files["base/manifest/AndroidManifest.xml"]
    far = bytes([0x0A, 0xFF, 0xFF, 0xFF, 0xFF, 0x0F])  # an element longer than the file
    for i, data in enumerate((manifest[:40], manifest.replace(b"org.harmonify.fixture", b"org.harmonify;fixture"), far)):
        with pytest.raises(ValueError):
            given.app_id(zip_of(tmp_path / f"{i}.aab", files | {"base/manifest/AndroidManifest.xml": data}))
    assert not given.bundle(FIXTURES / "minimal.apk")
    # an APK that carries a BundleConfig.pb among its own files is still an APK, copied as it is
    with zipfile.ZipFile(FIXTURES / "minimal.apk") as z:
        odd = zip_of(tmp_path / "odd.apk", {n: z.read(n) for n in z.namelist()} | {"BundleConfig.pb": b""})
    assert not given.bundle(odd)


def test_only_one_apps_set_is_read(tmp_path):
    for i, members in enumerate((
            {"notes.txt": b"x"},  # no APK
            {"config.arm64_v8a.apk": PART},  # parts without their base
            {"base.apk": BASE, "other.apk": (FIXTURES / "needs.apk").read_bytes()},  # two whole APKs
            {"base.apk": BASE, "config.apk": another_apps(tmp_path / "another.apk")},  # another app's part
            {"base.apk": BASE[:100]},  # a damaged APK
            {"toc.pb": bytes([0x0A, 0x02, 0x12, 0x09]), "splits/base-master.apk": BASE},  # a damaged bundletool toc
    )):
        with pytest.raises(ValueError):
            given.read(zip_of(tmp_path / f"{i}.xapk", members))
    # an .xapk's expansion files, and App Manager's at the top of its set
    for obb in ("Android/obb/org.harmonify.fixture/main.1.obb", "main.1.org.harmonify.fixture.obb"):
        with pytest.raises(config.ConfigError) as e:
            given.read(zip_of(tmp_path / "Game.xapk", {"base.apk": BASE, obb: b"x"}))
        assert e.value.key == "migrate.apk_set_obb"
