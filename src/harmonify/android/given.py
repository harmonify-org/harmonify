"""An Android app the user gives with --app, ready built: an APK; a split APK set, one app as a base APK and the
parts its install adds (screen densities, languages, processors): bundletool's .apks, an .xapk or an .apkm, any zip of
one app's APKs; or an App Bundle (.aab). What it is, read without unpacking, and saving it as the migration's
original: the APK as records/original-app.apk, where every reader of the original looks; a set's base APK there and
its parts in a folder beside it, which its install adds (adb install-multiple); an App Bundle made into one APK for
every device by bundletool, so nothing after the save tells it from an APK."""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import IO

from harmonify import config
from harmonify.android import apk
from harmonify.messages import printable
from harmonify.system import env as system_env
from harmonify.system import files
from harmonify.toolchain import bundletool, paths

# a set's APKs: at its top, or in bundletool's splits/ and asset-slices/ (its standalones/ are whole APKs for Androids
# before 5.0)
MEMBER = re.compile(r"(?:splits/|asset-slices/)?[^/]+\.apk")
DEBUG_ALIAS, DEBUG_PASSWORD = "androiddebugkey", "android"  # the Android Gradle plugin's debug key's, known to all
BUNDLE_SECONDS = 1800  # bundletool's limit for a large app's bundle


def app_id(path: Path) -> str:
    """The app ID of a split set or an App Bundle; ValueError for neither (ConfigError as read())."""
    return apk.bundle_package(path) if bundle(path) else read(path)[2]


def bundle(path: Path) -> bool:
    """Whether `path` is an App Bundle: a zip with its BundleConfig.pb and no APK's manifest (an APK holds any file)."""
    try:
        with zipfile.ZipFile(path) as z:
            return "BundleConfig.pb" in (names := z.namelist()) and "AndroidManifest.xml" not in names
    except apk.ERRORS:  # a damaged zip: refused as not an app (_apk)
        return False


def read(path: Path) -> tuple[str, list[str], str]:
    """A split set's base APK and parts (their names in the zip), and its app ID. ValueError when `path` isn't a zip
    of one app's APKs with one base; ConfigError for one that holds expansion files (OBB) as well."""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            variant = _variant(z)
            heads = {}
            for name in filter(MEMBER.fullmatch, names):
                if variant is None or name in variant:
                    with z.open(name) as f:
                        heads[name] = apk.head(f)
    except (*apk.ERRORS, TypeError, AttributeError) as e:  # the last two: a toc.pb field of another type than its own
        raise ValueError(f"{type(e).__name__}: {e}") from None
    bases = [n for n, (_, split) in heads.items() if not split]
    if len(bases) != 1 or len({package for package, _ in heads.values()}) != 1:
        raise ValueError("not one app's base APK and its parts")
    # expansion files, which a store's install puts on the phone's storage: in Android/obb/ (an .xapk) or at the top
    # (App Manager's sets)
    if any(n.lower().endswith(".obb") for n in names):
        raise config.ConfigError.keyed("migrate.apk_set_obb", path=path)
    return bases[0], [n for n in heads if n != bases[0]], heads[bases[0]][0]


def _variant(z: zipfile.ZipFile) -> set[str] | None:
    """bundletool's .apks: the APKs of its split variant for the oldest Android, from its toc.pb, and its asset packs
    installed with the app. Its other variants hold the same app for newer Androids, only smaller or quicker to start,
    and install-multiple refuses a part twice; its other asset packs a store sends later. None for another set."""
    if "toc.pb" not in z.namelist() or (info := z.getinfo("toc.pb")).file_size > apk.MAX_MANIFEST:
        return None  # another set's own toc.pb, or one too large: read as any other set
    oldest: tuple[int, set[str]] | None = None
    toc = z.read(info)
    for variant in _all(toc, 1):  # its fields: bundletool's commands.proto and targeting.proto
        paths = {_first(a, 2).decode() for s in _all(variant, 2) for a in _all(s, 2)}  # type: ignore[union-attr]
        sdk = _first(variant, 1, 1, 1, 1, 1) or 0  # its targeting's SDK's first value's minimum
        if any(p.startswith("splits/") for p in paths) and (oldest is None or sdk < oldest[0]):  # type: ignore[operator]
            oldest = sdk, paths  # type: ignore[assignment]
    if oldest is None:
        return None
    # an asset pack: its name and delivery (1: with the app), then its APKs
    packs = [s for s in _all(toc, 3) if _first(s, 1, 4) == 1]
    return oldest[1] | {_first(a, 2).decode() for s in packs for a in _all(s, 2)}  # type: ignore[union-attr]


def _all(message: int | bytes, number: int) -> list[bytes]:
    return [v for k, v in apk.fields(message) if k == number]  # type: ignore[arg-type,misc]


def _first(message: int | bytes, *path: int) -> int | bytes | None:
    """The value at `path`, the field numbers from `message` down; None when one is missing."""
    for number in path:
        message = next((v for k, v in apk.fields(message) if k == number), None)  # type: ignore[arg-type,assignment]
        if message is None:
            return None
    return message


def save(src: Path, data: Path, rel: str, parts: str) -> bool:
    """`src` saved under `data`: an APK, or the one an App Bundle makes, as `rel`; a set's base APK as `rel` and its
    parts in the new folder `parts`. Whether there were parts. ConfigError when `src` can't be read (_refused) or made
    into an APK; OSError for a write."""
    if bundle(src):
        _universal(src, data, rel)
        return False
    base, others = None, []
    if _set(src):
        try:
            base, others = read(src)[:2]
        except (ValueError, *apk.ERRORS) as e:
            raise _refused(src, e) from None
    if others:
        with zipfile.ZipFile(src) as z:  # their sizes as the zip says: a crafted one is cut off at the read (_copy)
            need = sum(z.getinfo(n).file_size for n in (base, *others))
        if need > (free := shutil.disk_usage(data).free):  # before a byte: a set may unpack to far more than its size
            raise config.ConfigError.keyed("migrate.copy_space", folder=(data / rel).parent, need=f"{need >> 20} MB",
                                           free=f"{free >> 20} MB")
        files.make_beneath(data, parts)
    for member, to in ((base, rel), *((n, f"{parts}/{i}.apk") for i, n in enumerate(others))):
        _copy(src, member, data, to)
    return bool(others)


def _universal(aab: Path, data: Path, rel: str) -> None:
    """The App Bundle `aab` made into one APK for every device (bundletool's universal mode), signed with harmonify's
    debug key as its own builds of the original are, and written to `rel` under `data`."""
    jdk = config.java_home()  # the checks made sure of one
    beside = (data / rel).parent  # where a kill's leftovers are swept, unless Java can't read it (Windows)
    with tempfile.TemporaryDirectory(dir=None if config.java_unreadable(beside) else beside,
                                     prefix=f"{Path(rel).name}-") as d:
        given = aab
        if config.java_unreadable(aab):  # Windows: Java reads its command line in the ANSI code page
            try:
                shutil.copyfile(aab, given := Path(d) / "app.aab")
            except OSError as e:
                raise _refused(aab, e) from None
        out = Path(d) / "app.apks"
        _run(aab, jdk, [str(paths.java(jdk)), "-Duser.language=en", "-jar", str(bundletool.jar()), "build-apks",
                        f"--bundle={given}", f"--output={out}", "--mode=universal", f"--ks={_debug_key(aab, jdk)}",
                        f"--ks-pass=pass:{DEBUG_PASSWORD}", f"--ks-key-alias={DEBUG_ALIAS}",
                        f"--key-pass=pass:{DEBUG_PASSWORD}"])
        _copy(out, "universal.apk", data, rel)


def _debug_key(aab: Path, jdk: Path) -> Path:
    """harmonify's debug key store: the Android Gradle plugin's in harmonify's Gradle home, which its builds of the
    original sign with; made here as the plugin makes it when no build has yet."""
    from harmonify.android.build import gradle_home  # a large module: only once an App Bundle is made

    ks = gradle_home() / "android/.android/debug.keystore"  # android.build.build_env's ANDROID_USER_HOME
    if ks.is_file():
        return ks
    ks.parent.mkdir(parents=True, exist_ok=True)
    tmp = ks.with_name(f".debug-{secrets.token_hex(4)}.keystore")
    try:
        _run(aab, jdk, [str(paths.keytool(jdk)), "-J-Duser.language=en", "-genkeypair", "-keystore", str(tmp),
                        "-storepass", DEBUG_PASSWORD, "-keypass", DEBUG_PASSWORD, "-alias", DEBUG_ALIAS,
                        "-keyalg", "RSA", "-keysize", "2048", "-validity", "10950",
                        "-dname", "C=US, O=Android, CN=Android Debug"])
        with contextlib.suppress(FileExistsError):  # another harmonify's, made meanwhile, is kept: one key for both
            os.link(tmp, ks)
    finally:
        tmp.unlink(missing_ok=True)
    return ks


def _run(aab: Path, jdk: Path, argv: list[str]) -> None:
    """One of Java's tools for `aab`; ConfigError migrate.aab_failed with its error line when it fails."""
    try:
        r = subprocess.run(argv, env=system_env.allowed() | {"JAVA_HOME": str(jdk)}, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=BUNDLE_SECONDS)
    except subprocess.TimeoutExpired:
        why = f"no answer within {BUNDLE_SECONDS // 60} min"
    except OSError as e:
        why = f"{type(e).__name__}: {e}"
    else:
        if r.returncode == 0:
            return
        lines = [line.strip() for line in (r.stdout + r.stderr).splitlines() if line.strip()]
        # bundletool's own line, "[BT:1.18.3] Error: ...", before its stack trace
        why = next((line.split("Error: ", 1)[1] for line in lines if "Error: " in line),
                   lines[-1] if lines else f"exit {r.returncode}")
    raise config.ConfigError.keyed("migrate.aab_failed", path=aab, why=printable(why[:300].rstrip(".")))


def _set(src: Path) -> bool:
    """Whether `src` is a zip of APKs rather than an APK, which is copied as it is."""
    try:
        with zipfile.ZipFile(src) as z:
            return "AndroidManifest.xml" not in z.namelist()
    except apk.ERRORS:
        return False


def _copy(src: Path, member: str | None, data: Path, rel: str) -> None:
    """`src`, or its zip `member`, written to the new file `rel` under `data` (mode 600, never through a link) and
    synced. A read that fails is `src`'s (_refused)."""
    with contextlib.ExitStack() as held:
        try:
            f: IO[bytes] = held.enter_context(open(src, "rb"))
            if member is not None:
                f = held.enter_context(held.enter_context(zipfile.ZipFile(f)).open(member))
        except apk.ERRORS as e:
            raise _refused(src, e) from None
        fd = files.open_beneath(data, rel, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as dst:
            while True:
                try:
                    block = f.read(1 << 20)
                except apk.ERRORS as e:
                    raise _refused(src, e) from None
                if not block:
                    break
                dst.write(block)
            dst.flush()
            os.fsync(dst.fileno())


def _refused(src: Path, e: BaseException) -> config.ConfigError:
    """A read of `src` that failed: its permissions (an OSError), else a damaged app (changed since --app read it)."""
    return config.ConfigError.keyed("migrate.copy_unreadable" if isinstance(e, OSError) else "migrate.apk_bad", path=src)
