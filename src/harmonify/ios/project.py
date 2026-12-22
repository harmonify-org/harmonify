"""An iOS app's Xcode project as harmonify reads it, through Xcode's own xcodebuild: its app schemes as the
Android Variant (module = the project, workspace or package relative to the root; name = the scheme;
app_id = the bundle ID; target = the app target's project and name). Xcode writes while it reads (swiftpm folders in
the bundle, resolved packages, a DerivedData folder for -list), so it reads a mirror of the project's Xcode files in a
temporary folder, never the user's own."""

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import posixpath
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from harmonify import config
from harmonify.android.project import HIDDEN, MAC, PICK, XCODE_BUNDLES, Project, Variant, skip
from harmonify.system.files import is_link
from harmonify.toolchain import xcode

APP = "com.apple.product-type.application"
SIMULATOR = "generic/platform=iOS Simulator"  # the build's destination
DEVICE = "generic/platform=iOS"  # an iPhone's
FILES = (".xcconfig",)
NAMES = ("Package.swift", "Package.resolved")  # a package's manifest and the versions it pins
SWIFTPM_DIRS = {"Sources", "Source", "src", "srcs", "Tests", "Plugins"}  # where SwiftPM looks for a package's targets
DERIVED = Path.home() / "Library/Developer/Xcode/DerivedData"  # where -list writes, whatever it is given
TIMEOUT = 300  # a read that resolves Swift packages fetches them first
XCODEBUILD = "/usr/bin/xcodebuild"
DEPENDENCY = re.compile(rb"\.package\s*\([^()]*\)")  # another package's `.package(path: "../Models")`
TARGET_PATH = re.compile(rb"\bpath\s*:\s*")
PLAIN = re.compile(rb'"([^"\\\n]*)"(?!\s*\+)')  # a plain string literal, not interpolated or added to
PLAYGROUND = re.compile(rb"\.iOSApplication\s*\(")  # a Swift Playgrounds app's product (AppleProductTypes)
ARGUMENT = re.compile(rb'\b(name|bundleIdentifier|displayVersion)\s*:\s*"([^"\\\n]*)"(?!\s*\+)')
# a Swift package's URL in project.pbxproj (XCRemoteSwiftPackageReference) or Package.swift (.package(url:))
PACKAGE_URL = re.compile(r'(?:repositoryURL\s*=\s*"|\.(?:package|binaryTarget)\s*\([^)]*?url:\s*")([^"]+)"')
NOT_THE_PROJECT = {".build", ".git", "DerivedData", "SourcePackages", "Pods", "node_modules"}


def package_hosts(root: Path) -> list[str]:
    """The hosts of every Swift package `root` (the ORIGINAL project) names: Package.resolved's pins (dependencies'
    dependencies too), project.pbxproj's package references, Package.swift's `.package(url:)` and
    `.binaryTarget(url:)`. https only ("name", or "name:port" off 443): an ssh or local package reaches nothing
    through the build box's proxy."""
    found: list[str] = []
    for top, dirs, names in os.walk(root):  # never into a link
        dirs[:] = [d for d in dirs if d not in NOT_THE_PROJECT and not is_link(Path(top, d))]
        for name in set(names) & {"Package.resolved", "project.pbxproj", "Package.swift"}:
            path = Path(top, name)
            try:
                text = "" if is_link(path) else path.read_text(encoding="utf-8", errors="replace")[:1 << 22]
            except OSError:
                continue
            if name == "Package.resolved":  # version 1 under "object", 2 and 3 at the top
                try:
                    obj = json.loads(text)
                except ValueError:
                    obj = {}
                pins = (obj.get("pins") or (obj.get("object") or {}).get("pins") or []) if isinstance(obj, dict) else []
                urls = [str(p.get("location") or p.get("repositoryURL") or "") for p in pins if isinstance(p, dict)]
            else:
                urls = PACKAGE_URL.findall(text)
            for url in urls:
                u = urlsplit(url.strip())
                with contextlib.suppress(ValueError):
                    if u.scheme == "https" and u.hostname:
                        host = u.hostname.lower() + (f":{u.port}" if u.port not in (None, 443) else "")
                        if host not in found:
                            found.append(host)
    return found


def _xcodebuild(argv: list[str], developer: str, cwd: str | None,
                timeout: float | None = None) -> tuple[int, str, str]:
    """xcodebuild's (exit code, output, errors); a timeout or a missing program is an error like any other. It runs in
    its own process group, ended whole on a timeout (or Ctrl-C, which its own session no longer gets): SwiftPM's git
    fetches are its children and would outlive it."""
    try:
        p = subprocess.Popen([XCODEBUILD, *argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, encoding="utf-8", errors="replace", cwd=cwd,
                             env=os.environ | {"DEVELOPER_DIR": developer}, start_new_session=True)
    except OSError as e:
        return 1, "", str(e)
    timeout = timeout or TIMEOUT
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, "", f"xcodebuild didn't answer within {timeout:.0f} s"
    finally:
        if p.returncode is None:
            with contextlib.suppress(OSError):
                os.killpg(p.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.communicate(timeout=5)  # a child that left the group may still hold the pipes
    return p.returncode, out, err


def _error(err: str) -> str:
    """xcodebuild's last error line, without its prefix."""
    lines = [ln.strip() for ln in err.splitlines() if "error:" in ln] or [ln.strip() for ln in err.splitlines()
                                                                          if ln.strip()]
    return lines[-1].split("error:", 1)[-1].strip() if lines else "no error text"


def _mirror(root: Path, to: Path) -> None:
    """The Xcode bundles, .xcconfig files and package manifests under `root`, at the same places under `to`: all
    that the schemes and build settings come from, and a local package's target folders and files (SwiftPM refuses a
    package whose target folder is missing): the default ones and those its own `path:` labels name. Never a link (or
    what is inside a linked folder): xcodebuild would read through it, outside the project."""
    def links(folder: str, names: list[str]) -> set[str]:
        return {n for n in names if is_link(os.path.join(folder, n))}

    for top, dirs, files in os.walk(root):  # followlinks=False
        rel = Path(top).relative_to(root)
        out = skip(top, dirs) | links(top, dirs)
        dirs[:] = [d for d in dirs if d not in out and not d.startswith(".")]  # Pods/ kept: its project
        package = "Package.swift" in files and not is_link(os.path.join(top, "Package.swift"))
        own = _target_names(Path(top, "Package.swift")) if package else set()
        targets = set(dirs) - NOT_THE_PROJECT if own is None else SWIFTPM_DIRS | own
        for d in [d for d in dirs if d.endswith(XCODE_BUNDLES) or package and d in targets]:
            shutil.copytree(Path(top) / d, to / rel / d, symlinks=True, ignore=lambda f, n: links(f, n) | skip(f, n))
            dirs.remove(d)
        for f in set(files) - links(top, files):
            if f.endswith(FILES) or f in NAMES or package and (own is None or f in own):
                (to / rel).mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(top) / f, to / rel / f, follow_symlinks=False)


def _target_names(manifest: Path) -> set[str] | None:
    """The first names of a package's own target `path:` labels, normalised as SwiftPM does (`"./Code/Foo"`: `Code`),
    which _mirror copies beside SwiftPM's default folders; None when one is the package folder itself (`"."` or `""`)
    or isn't a plain string, so the whole folder is copied. A name only picks among the folder's children: `..` or a
    link is never one."""
    try:
        text = DEPENDENCY.sub(b"", manifest.read_bytes())
    except OSError:
        return set()
    names = set()
    for label in TARGET_PATH.finditer(text):
        if (plain := PLAIN.match(text, label.end())) is None:
            return None
        value = posixpath.normpath(plain[1].decode("utf-8", "replace"))
        if value == ".":
            return None
        names.add(value.split("/")[0])
    return names


def _derived() -> set[str]:
    try:
        return {d.name for d in DERIVED.iterdir()}
    except OSError:
        return set()


def _sweep_derived(before: set[str], names: set[str], tmp: str) -> None:
    """The DerivedData folders Xcode made for the mirror (in `tmp`) while it read: new since `before`, named after one
    of `names` (`name`-<hash>, a space in it an underscore: My_App-<hash>). -list writes only Logs/ there, no
    info.plist naming the workspace; one naming a workspace outside `tmp` is the user's Xcode's (opened meanwhile),
    kept."""
    names = {f"{n.replace(' ', '_') if u else n}-" for n in names for u in (False, True)}
    for d in _derived() - before:
        if d.startswith(tuple(names)) and _mirrors(DERIVED / d, tmp):
            shutil.rmtree(DERIVED / d, ignore_errors=True)


def _mirrors(folder: Path, tmp: str) -> bool:
    """No info.plist (all -list writes), or one whose WorkspacePath is in `tmp`; an unreadable one is kept."""
    try:
        where = plistlib.loads((folder / "info.plist").read_bytes()).get("WorkspacePath")
    except FileNotFoundError:
        return True
    except Exception:  # a cut or odd plist: plistlib raises more than its documented errors
        return False
    real = os.path.realpath(tmp)  # macOS: /var/folders is /private/var/folders
    return isinstance(where, str) and os.path.commonpath([real, os.path.realpath(where)]) == real


def _flags(marker: Path) -> tuple[list[str], str | None]:
    """xcodebuild's arguments for `marker` and the folder it runs in (a Swift package is read from its folder)."""
    if marker.suffix == ".xcworkspace":
        return ["-workspace", str(marker)], None
    if marker.suffix == ".xcodeproj":
        return ["-project", str(marker)], None
    return [], str(marker.parent)


def _json(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _pod_schemes(folder: Path) -> set[str]:
    """The schemes of CocoaPods' Pods project in `folder` (where `pod install` puts it), shared or the user's: a
    workspace lists them beside the app's. Reading one would only find no app (no application PRODUCT_TYPE)."""
    pods = folder / "Pods/Pods.xcodeproj"
    return {p.stem for pattern in ("xcshareddata/xcschemes/*.xcscheme", "xcuserdata/*.xcuserdatad/xcschemes/*.xcscheme")
            for p in pods.glob(pattern)}


def _playground(manifest: Path) -> list[dict[str, str]]:
    """The plain string arguments of each `.iOSApplication(...)` product in `manifest`: a Swift Playgrounds app's,
    which Xcode lists (its scheme named after the package, not the product) but gives no build settings."""
    try:
        text = manifest.read_bytes()
    except OSError:
        return []
    found = []
    for product in PLAYGROUND.finditer(text):
        depth, end = 1, product.end()
        while depth and end < len(text):
            depth += {40: 1, 41: -1}.get(text[end], 0)
            end += 1
        found.append({k.decode(): v.decode("utf-8", "replace") for k, v in ARGUMENT.findall(text, product.end(), end)})
    return found


@contextlib.contextmanager
def _mirrored(root: Path, marker: Path) -> Iterator[tuple[str, Path, list[str], str | None, set[str]]]:
    """A mirror of `root`'s Xcode files in a temporary folder (its path, the mirror's, and xcodebuild's arguments and
    folder for `marker` in it), with the DerivedData folders Xcode made for it swept when it ends: those named after
    one of the yielded names, which the caller may add to."""
    module = Path(os.path.relpath(marker, root)).as_posix()
    # Xcode names the DerivedData folder after the project, or a package's folder (the mirror's: "app" at its root)
    # with or without .swiftpm (Xcode 26), or the package's own name, which -list gives as the workspace's (Xcode 27)
    folder = Path("app", module).parent.name if marker.name == "Package.swift" else marker.stem
    names = {folder, folder.removesuffix(".swiftpm")}
    before = _derived()
    with tempfile.TemporaryDirectory(prefix="harmonify-xcode-") as tmp:
        mirror = Path(tmp) / "app"
        try:
            _mirror(root, mirror)
            yield tmp, mirror, *_flags(mirror / module), names
        finally:
            _sweep_derived(before, names, tmp)


def resolve(root: Path, marker: Path, scheme: str, into: Path, developer: str, timeout: float) -> str:
    """The Swift packages of `marker`'s `scheme` (xcodebuild refuses a workspace without one) in `root` (the ORIGINAL:
    never build-copy/, agent-written code) resolved into
    `into`, outside any box, as the read resolves them: Xcode downloads a binary package itself, past the build
    box's proxy, so the boxed build finds it there instead. Xcode's error, or "" when resolved. `timeout`:
    the build's own, never the read's: an app's binary packages are hundreds of MB (Firebase's: over TIMEOUT on a
    busy Mac, measured, which left a boxed build none)."""
    with _mirrored(root, marker) as (_, _, flags, cwd, _):
        code, _, err = _xcodebuild(["-resolvePackageDependencies", *flags, "-scheme", scheme,
                                    "-clonedSourcePackagesDirPath", str(into)], developer, cwd, timeout)
    return "" if code == 0 else _error(err)


def bundle_ids(root: Path, v: Variant) -> set[str]:
    """`v`'s app target's bundle ID in each configuration of its Xcode project: an archived .ipa is Release's, which
    may differ from Debug's (com.x.app.debug), the one read() keeps. Debug's alone when Xcode can't say more."""
    ids = {v.app_id} if v.app_id else set()
    if v.target is None or (x := xcode.installed()) is None:  # a Swift package's app: one bundle ID
        return ids
    project, target = v.target
    with _mirrored(root, root / v.module) as (tmp, mirror, _, _, _):
        flags = ["-project", str(mirror / project), "-clonedSourcePackagesDirPath", str(Path(tmp) / "packages")]
        code, out, _ = _xcodebuild(["-list", "-json", *flags], x.developer, None)
        listed = _json(out) if code == 0 else None
        configurations = (listed.get("project") or {}).get("configurations") if isinstance(listed, dict) else None
        for c in [c for c in configurations or [] if isinstance(c, str) and c != "Debug"]:
            code, out, _ = _xcodebuild(["-showBuildSettings", "-json", *flags, "-target", target, "-configuration", c],
                                       x.developer, None)  # -target takes no -derivedDataPath
            ids |= {b["buildSettings"]["PRODUCT_BUNDLE_IDENTIFIER"] for b in (_json(out) if code == 0 else None) or []
                    if isinstance(b, dict) and isinstance(b.get("buildSettings"), dict)
                    and isinstance(b["buildSettings"].get("PRODUCT_BUNDLE_IDENTIFIER"), str)}
    return ids


def read(root: Path, marker: Path, device: str = "simulator") -> Project:
    """The apps Xcode lists for `marker` (`root`: the folder migrated): one per application for `device` (the iOS
    Simulator, or an iPhone) that a scheme builds, by its own scheme where it has one; the other schemes
    building it (an extension's) are HIDDEN, a Mac app's scheme MAC. A Swift Playgrounds app (a .swiftpm folder's)
    comes from its manifest's one `.iOSApplication` product. Refused with migrate.ios_needs_xcode,
    migrate.ios_read_failed (xcodebuild's own error), migrate.swiftpm_several or migrate.no_ios_app."""
    x = xcode.installed()
    if x is None or not xcode.supported(x):
        raise config.ConfigError.keyed("migrate.ios_needs_xcode", path=marker, min=xcode.MIN_MAJOR)
    module = Path(os.path.relpath(marker, root)).as_posix()
    apps: dict[tuple[str, str], Variant] = {}  # (app target, bundle ID): the scheme kept for that app
    extensions: set[str] = set()  # the kept schemes that build an app extension too
    hidden: list[Variant] = []
    label, failed = None, ""
    # Xcode builds a Swift Playgrounds app's .app only in a .swiftpm folder: elsewhere it builds no app
    playground = _playground(marker) if marker.name == "Package.swift" and marker.parent.name.endswith(".swiftpm") \
        else []
    with _mirrored(root, marker) as (tmp, mirror, flags, cwd, names):
        packages = ["-clonedSourcePackagesDirPath", str(Path(tmp) / "packages")]
        code, out, err = _xcodebuild(["-list", "-json", *flags, *packages], x.developer, cwd)
        listing = _json(out) if code == 0 else None
        if not isinstance(listing, dict):
            raise config.ConfigError.keyed("migrate.ios_read_failed", path=marker, error=_error(err))
        listed = listing.get("project") or listing.get("workspace") or {}
        if isinstance(listed.get("name"), str):
            names.add(listed["name"])
        pods = _pod_schemes((mirror / module).parent)
        # shortcut: one -showBuildSettings per scheme (seconds each); a pod scheme no Pods file names is read too.
        # No -sdk: with -sdk iphonesimulator a Mac app's SUPPORTED_PLATFORMS says iphonesimulator too
        for scheme in [s for s in listed.get("schemes") or [] if s not in pods]:
            argv = ["-showBuildSettings", "-json", *flags, *packages, "-scheme", scheme, "-configuration", "Debug",
                    "-derivedDataPath", str(Path(tmp) / "dd")]
            # an iOS app with Mac Catalyst on answers for the Mac (Xcode 27.2): read again as the build builds it
            # (a Mac app refuses that destination)
            for where in ([], ["-destination", SIMULATOR]):
                code, out, err = _xcodebuild([*argv, *where], x.developer, cwd)
                every = [e["buildSettings"] for e in (_json(out) if code == 0 else None) or []
                         if isinstance(e, dict) and isinstance(e.get("buildSettings"), dict)]
                if not any(b.get("IS_MACCATALYST") == "YES" for b in every):
                    break
            if code != 0:
                failed = _error(err)
                continue
            built = [b for b in every if b.get("PRODUCT_TYPE") == APP
                     # Xcode 27 answers a Watch app's scheme with its watchOS app (26 gives none): not the phone's
                     and {"1", "2"} & set(b.get("TARGETED_DEVICE_FAMILY", "1").split(","))]
            ext = any(str(b.get("PRODUCT_TYPE", "")).endswith("app-extension") for b in every)
            platform = "iphoneos" if device == "iphone" else "iphonesimulator"  # a device-only app builds for an iPhone
            found = [b for b in built if platform in b.get("SUPPORTED_PLATFORMS", "").split()]
            if not built:
                if _json(out) == [] and len(playground) == 1:  # a Swift Playgrounds app's scheme: no build settings
                    p = playground[0]
                    v = Variant(module, scheme, p.get("bundleIdentifier"), "", p.get("displayVersion"),
                                title=p.get("name"))
                    apps[(scheme, v.app_id or "")] = v
                    label = label or v.title
                continue
            b = (found or built)[0]
            target, bundle = b.get("TARGET_NAME") or scheme, b.get("PRODUCT_BUNDLE_IDENTIFIER") or None
            title = b.get("INFOPLIST_KEY_CFBundleDisplayName") or b.get("PRODUCT_NAME") or None
            where = Path(os.path.relpath(os.path.realpath(b.get("PROJECT_FILE_PATH") or tmp),
                                         os.path.realpath(mirror)))  # macOS: /var is /private/var
            xcode_target = (where.as_posix(), b["TARGET_NAME"]) if where.suffix == ".xcodeproj" \
                and ".." not in where.parts and "TARGET_NAME" in b else None  # a Swift package's: none
            v = Variant(module, scheme, bundle, "", b.get("MARKETING_VERSION") or None, xcode_target, title=title,
                        offer=PICK if found else MAC)
            if not found:  # a Mac app
                hidden.append(v)
                continue
            # an extension's scheme builds its app too: one choice per app, the app's own scheme if there is
            # one (named after its target, else one that builds no extension), never just the first listed
            app = (target, bundle or "")
            if app not in apps or scheme == target or (
                    apps[app].name != target and apps[app].name in extensions and not ext):
                if app in apps:
                    hidden.append(replace(apps[app], offer=HIDDEN))
                apps[app] = v
                if ext:
                    extensions.add(scheme)
            else:
                hidden.append(replace(v, offer=HIDDEN))
            label = label or title
    if not apps:
        if failed:
            raise config.ConfigError.keyed("migrate.ios_read_failed", path=marker, error=failed)
        if len(playground) > 1:
            raise config.ConfigError.keyed("migrate.swiftpm_several", path=marker.parent)
        raise config.ConfigError.keyed("migrate.no_ios_app", path=marker)
    return Project(root, (*apps.values(), *hidden), label)
