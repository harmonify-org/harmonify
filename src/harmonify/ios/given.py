"""An iOS app the user gives with --app: an .ipa, a .app or an Xcode archive's app, the last two zipped or not. What
it is, read without unpacking, and saving it as the migration's original (records/original-app.app), where step 3 puts the app it
builds; step 3 then doesn't build. A device build's entitlements are kept as step 3 keeps a build's, for its signing
on the iPhone."""

from __future__ import annotations

import plistlib
import secrets
import struct
import subprocess
import zipfile
import zlib
from xml.parsers.expat import ExpatError
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from harmonify import config
from harmonify.android import apk
from harmonify.system import files
from harmonify.toolchain import unpack

PLIST_LIMIT = 1 << 20  # an Info.plist
COMMANDS_LIMIT = 1 << 20  # a Mach-O's load commands
FAT = {0xCAFEBABE: 20, 0xCAFEBABF: 32}  # big-endian magic: the size of each architecture's entry
THIN = {0xFEEDFACE: 28, 0xFEEDFACF: 32}  # little-endian magic: the header's size
ENCRYPTION = (0x21, 0x2C)  # LC_ENCRYPTION_INFO, LC_ENCRYPTION_INFO_64: cryptid at offset 16
DEVICE, SIMULATOR = "iphoneos", "iphonesimulator"  # Xcode's DTPlatformName
# what a signing profile adds to every app it signs: harmonify's own profile decides them on the iPhone
PROFILE = ("application-identifier", "com.apple.developer.team-identifier", "get-task-allow", "beta-reports-active")


@dataclass(frozen=True)
class App:
    bundle: str
    platform: str  # DTPlatformName: DEVICE, SIMULATOR, or a watch, TV or Mac platform
    iphone: bool  # UIDeviceFamily names the iPhone, or names nothing
    encrypted: bool  # an App Store or TestFlight download: its executable's cryptid is set


def archived(path: Path) -> Path:
    """The app in an Xcode archive (Product > Archive's .xcarchive, Products/Applications/<App>.app), else `path`.
    Refuses an archive without exactly one app (a framework's)."""
    if not (path.suffix.lower() == ".xcarchive" and path.is_dir()):
        return path
    apps = [p for p in (path / "Products/Applications").glob("*.app") if p.is_dir()]
    if len(apps) != 1:
        raise config.ConfigError.keyed("migrate.ios_archive_no_app", path=path)
    return apps[0]


def kind(path: Path) -> str:
    """What --apk names: "android" (an APK), "ios" (a .app, or a zip holding one: an .ipa, a zipped .app or a zipped
    Xcode archive), or ""."""
    if path.is_dir():
        return "ios" if (path / "Info.plist").is_file() else ""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
    except apk.ERRORS:  # a damaged zip: Android's reader refuses it as main did
        return ""
    if "AndroidManifest.xml" in names:
        return "android"
    return "ios" if _root(names) is not None else ""


def _root(names: list[str]) -> str | None:
    """The app's folder in a zip: Payload/<App>.app (an .ipa), <App>.app (a zipped .app) or
    <X>.xcarchive/Products/Applications/<App>.app (a zipped Xcode archive); None for none or several."""
    found = set()
    for n in names:
        parts = n.split("/")
        if n.endswith(".app/Info.plist") and (len(parts) == 2 or len(parts) == 3 and parts[0] == "Payload"
                                              or len(parts) == 5 and parts[0].lower().endswith(".xcarchive")
                                              and parts[1:3] == ["Products", "Applications"]):
            found.add(n.removesuffix("/Info.plist"))
    return found.pop() if len(found) == 1 else None


def read(path: Path) -> App:
    """The app's Info.plist and its executable's header. ValueError when it isn't an iOS app harmonify can read."""
    try:
        if path.is_dir():
            info = _plist((path / "Info.plist").read_bytes())
            with open(path / _executable(info), "rb") as f:
                encrypted = _encrypted(f)
        else:
            with zipfile.ZipFile(path) as z:
                if (root := _root(z.namelist())) is None:
                    raise ValueError("no app in it")
                plist = z.getinfo(f"{root}/Info.plist")
                if plist.file_size > PLIST_LIMIT:
                    raise ValueError("Info.plist too large")
                info = _plist(z.read(plist))
                with z.open(f"{root}/{_executable(info)}") as f:
                    encrypted = _encrypted(f)
    except (*apk.ERRORS, ExpatError, plistlib.InvalidFileException) as e:
        raise ValueError(str(e)) from None
    bundle, family = info.get("CFBundleIdentifier"), info.get("UIDeviceFamily")
    if not isinstance(bundle, str) or not bundle:
        raise ValueError("no bundle ID")
    platforms = info.get("CFBundleSupportedPlatforms")
    platform = info.get("DTPlatformName") or (platforms[0] if isinstance(platforms, list) and platforms else "")
    return App(bundle, str(platform).lower(),
               not isinstance(family, list) or not family or any(str(v) == "1" for v in family), encrypted)


def _plist(data: bytes) -> dict:
    info = plistlib.loads(data)
    if not isinstance(info, dict):
        raise ValueError("Info.plist isn't a dictionary")
    return info


def _executable(info: dict) -> str:
    name = info.get("CFBundleExecutable")
    if not isinstance(name, str) or not name or "/" in name or name in (".", ".."):
        raise ValueError("no executable named")
    return name


def _encrypted(f: IO[bytes]) -> bool:
    """Whether any architecture of the Mach-O `f` has a set cryptid. ValueError when it isn't a Mach-O."""
    magic = struct.unpack(">I", f.read(4))[0]
    if magic not in FAT:
        return _thin(f, 0)
    count = struct.unpack(">I", f.read(4))[0]
    offsets = []
    for _ in range(min(count, 16)):
        entry = f.read(FAT[magic])
        offsets.append(struct.unpack_from(">iiQ" if magic == 0xCAFEBABF else ">iiI", entry)[2])
    return any(_thin(f, at) for at in offsets)


def _thin(f: IO[bytes], at: int) -> bool:
    f.seek(at)
    magic, _cpu, _sub, _type, ncmds, size = struct.unpack("<IiiIII", f.read(24))
    if magic not in THIN:
        raise ValueError("the executable isn't a Mach-O file")
    f.seek(at + THIN[magic])
    commands, pos = f.read(min(size, COMMANDS_LIMIT)), 0
    for _ in range(ncmds):
        if pos + 20 > len(commands):
            break
        cmd, length = struct.unpack_from("<II", commands, pos)
        if cmd in ENCRYPTION and struct.unpack_from("<I", commands, pos + 16)[0] != 0:
            return True
        if length < 8:
            break
        pos += length
    return False


def check(app: App) -> None:
    """Refuses an app no migration can run: not an iPhone app, or an App Store download."""
    if app.platform not in (DEVICE, SIMULATOR) or not app.iphone:
        raise config.ConfigError.keyed("ios_run.not_iphone")
    if app.encrypted:
        raise config.ConfigError.keyed("migrate.ios_app_encrypted")


def fits(platform: str, device: str) -> None:
    """Refuses a device build for a migration in the iOS Simulator, and a Simulator build for one on the iPhone."""
    if device == "iphone" and platform == SIMULATOR:
        raise config.ConfigError.keyed("migrate.ios_app_simulator")
    if device != "iphone" and platform == DEVICE:
        raise config.ConfigError.keyed("migrate.ios_app_device")


def keep(src: Path, data: Path) -> None:
    """`src` saved as `data`/records/original-app.app, with the entitlements its signature asks for."""
    from harmonify.android.build import ORIGINAL_APP
    from harmonify.ios.build import ENTITLEMENTS

    _save(src, data, f"records/{ORIGINAL_APP}")
    asked = _asked(entitlements(data / "records" / ORIGINAL_APP))
    files.atomic_write(data / "records" / ENTITLEMENTS, plistlib.dumps(asked), mode=0o600, prefix=".entitlements-")


def _save(src: Path, data: Path, rel: str) -> None:
    """By a temp folder renamed over the old one: a .app copied with its links as links, a zip unpacked with its
    permission bits (the app's executable) and links (a framework's), refused whole when one points out of it."""
    from harmonify.ios import build

    if src.is_dir():
        build._copy(src, data, rel)
        return
    tmp = f"{rel}.tmp-{secrets.token_hex(4)}"  # build._sweep's pattern: a killed save's folder goes with step 3's
    try:
        with zipfile.ZipFile(src) as z:
            root = _root(z.namelist())
        if root is None:
            raise config.ConfigError.keyed("migrate.ios_app_bad", path=src)
        try:
            unpack.unzip(src, data / tmp)
        except unpack.Unsafe:
            raise config.ConfigError.keyed("migrate.zip_unsafe", zip=src.name) from None
        except (zipfile.BadZipFile, zlib.error, EOFError):  # a damaged member read() never opened
            raise config.ConfigError.keyed("migrate.ios_app_bad", path=src) from None
        files.remove_tree(data, rel)
        files.rename_beneath(data, f"{tmp}/{root}", data, rel)
    finally:
        files.remove_tree(data, tmp)


def _asked(signed: dict) -> dict:
    """What the app asks for, out of what its signature holds: its profile's keys left out, its own keychain group
    (application-identifier's) too, and a push environment as an Xcode project names it (a development profile
    refuses production)."""
    own = signed.get("application-identifier")
    asked = {k: v for k, v in signed.items() if k not in PROFILE}
    if isinstance(groups := asked.get("keychain-access-groups"), list):
        if not (groups := [g for g in groups if g != own]):
            del asked["keychain-access-groups"]
        else:
            asked["keychain-access-groups"] = groups
    if "aps-environment" in asked:
        asked["aps-environment"] = "development"
    return asked


def entitlements(app: Path) -> dict:
    """What the app's signature asks for (a development or ad-hoc build's); none for an unsigned app (a Simulator
    build), or when codesign can't read it."""
    try:
        r = subprocess.run(["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", str(app)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        asked = plistlib.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException):
        return {}
    return asked if isinstance(asked, dict) else {}
