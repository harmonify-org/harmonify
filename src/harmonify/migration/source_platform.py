"""Which app a folder holds, Android or iOS, asked before anything Android-only reads it, and which one a migration
was made from (records/migration.json's source_platform, written at creation)."""
from __future__ import annotations

import os
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath

from harmonify import config
from harmonify.android import project
from harmonify.migration import layout
from harmonify.migration.layout import Migration
from harmonify.report.source_size import SKIP_DIRS
from harmonify.system import files, host
from harmonify.system.files import is_link

PKG = Path(__file__).resolve().parents[1]  # src/harmonify
_BLOCK = re.compile(r"^<!-- (\w+) -->\n", re.M)
_PRODUCT_LIMIT = 1 << 24  # Large app projects can have several MB of Xcode metadata.


def ios_marker(folder: Path) -> Path | None:
    """What Xcode opens for the app in `folder` itself: a workspace (CocoaPods writes one beside the project, and it
    holds the pods), else a project, else a Swift package; None when there is none. One inside a .xcodeproj is
    Xcode's own, never the app's."""
    try:
        names = sorted(e.name for e in os.scandir(folder) if not is_link(e.path))
    except OSError:
        return None
    # shortcut: several workspaces or projects in one folder take the first by name; the scheme pick decides later
    for suffix in (".xcworkspace", ".xcodeproj"):
        if (hit := next((n for n in names if n.endswith(suffix) and (folder / n).is_dir()), None)) is not None:
            return folder / hit
    return folder / "Package.swift" if "Package.swift" in names and (folder / "Package.swift").is_file() else None


def builds_no_app(marker: Path) -> bool:
    """`marker` is known to build no app: an Xcode project whose targets are all frameworks or libraries (a vendored
    SDK's), or a Swift package with a library and no iOS app product. A workspace, or a file harmonify can't read or
    that names no product, may be an app."""
    if marker.suffix != ".xcodeproj" and marker.name != "Package.swift":
        return False
    source = marker / "project.pbxproj" if marker.suffix == ".xcodeproj" else marker
    try:
        data = files.read_beneath(marker.parent, source.relative_to(marker.parent), _PRODUCT_LIMIT)
    except OSError:
        return False
    if data is None or len(data) > _PRODUCT_LIMIT:
        return False
    text = data.decode("utf-8", errors="replace")
    if marker.suffix == ".xcodeproj":
        types = re.findall(r'productType = "?([\w.-]+)', text)
        return bool(types) and not any(t.startswith("com.apple.product-type.application") for t in types)
    return ".library(" in text and "iOSApplication" not in text


def _ios(path: Path) -> Path | None:
    """The iOS app at `path`, else exactly one one level below it (never above: a folder of an Android project
    holding an iOS app is the both case, from below). Refused with migrate.several_ios."""
    if (marker := ios_marker(path)) is not None:
        return marker
    try:
        below = sorted(d for d in path.iterdir() if d.is_dir() and not is_link(d) and not d.name.startswith(".")
                       and d.name not in SKIP_DIRS and not d.name.endswith((".xcodeproj", ".xcworkspace")))
    except OSError:
        below = []
    found = [(d, m) for d in below if (m := ios_marker(d)) is not None]
    if len(found) > 1:
        raise config.ConfigError.keyed("migrate.several_ios", path=path, names=", ".join(d.name for d, _ in found))
    return found[0][1] if found else None


def found(path: Path, *, upward: bool = True) -> dict[str, Path]:
    """The apps `path` holds: "android" its Gradle root (upward and one level below), "ios" what Xcode opens. A
    folder with several Android projects is refused."""
    path = Path(os.path.abspath(path))
    out: dict[str, Path] = {}
    refused = None
    try:
        out["android"] = project.find_root(path, upward=upward)
    except config.ConfigError as e:
        if e.key not in ("migrate.no_project", "migrate.no_app_module"):
            raise
        refused = e
    try:
        if (ios := _ios(path)) is not None:
            out["ios"] = ios
    except config.ConfigError:  # several (samples, a Flutter app's ios/ and macos/): the Android app beside them
        if not out:
            raise
    if "ios" in out and out["ios"].parent != path and refused is not None:  # an iOS app below the folder
        if refused.key == "migrate.no_app_module":
            # a Gradle project's own folder holding sample-ios/ (a KMP library): off a Mac that runs iOS apps, the
            # Android project it is; on one, its iOS app, the whole folder copied, as its Xcode build phase runs the
            # root's ./gradlew (Kotlin/swift-export-sample's appleApp/)
            if refused.params["path"] == path and not ios_host():
                raise refused
            return out  # a settings file far above (~/settings.gradle) says nothing about this folder
        roots = []
        for d in sorted(_folders(path)):  # Repo/android/MyApp beside Repo/ios: the both case, two folders down
            try:
                roots.append(project.find_root(d, upward=False))
            except config.ConfigError as e:  # no project there; several (Repo/android/A and B) refused as ever
                if e.key not in ("migrate.no_project", "migrate.no_app_module"):
                    raise
        if len(roots) > 1:  # Repo/a and Repo/b: which one is the user's to say
            raise config.ConfigError.keyed("migrate.several_projects", path=path, names=", ".join(
                Path(os.path.relpath(r, path)).as_posix() for r in roots))
        if roots:
            out["android"] = roots[0]
    return out


_GRADLE = (*project.SETTINGS, *project.SCRIPTS)
_DEPENDENCIES = SKIP_DIRS - {"build"}  # node_modules, Pods...: no Gradle file in them is the app's; find_root may
# take a project in build/ (zip_ios_only's table)


def _folders(d: Path) -> list[Path]:
    try:
        return [c for c in d.iterdir() if c.is_dir() and not is_link(c) and not c.name.startswith(".")
                and c.name not in _DEPENDENCIES and not c.name.endswith((".xcodeproj", ".xcworkspace"))]
    except OSError:
        return []


def zip_ios_only(path: Path) -> bool:
    """`path`, a zip, holds an iOS app and no Gradle file anywhere, so it can't hold an Android app: read from its
    member names alone, before setup, without unpacking. Any zip it can't read is left to the unpack to say."""
    try:
        with zipfile.ZipFile(path) as z:
            names = [PurePosixPath(n.replace("\\", "/")).parts for n in z.namelist()]  # Windows' tools may write backslashes
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, RuntimeError, NotImplementedError, EOFError):
        return False
    names = [p for p in names if p and p[0] != "__MACOSX"]
    gradle = {n.lower() for n in _GRADLE}
    if any(p[-1].lower() in gradle and not _DEPENDENCIES.intersection(p) for p in names):  # in any other folder and
        return False  # case: find_root may take it (build/, Windows); never React Native's in node_modules
    names = [p for p in names if not SKIP_DIRS.intersection(p)]
    return any(n.endswith((".xcodeproj", ".xcworkspace")) for p in names for n in p) or \
        any(p[-1] == "Package.swift" for p in names)


def ios_host() -> bool:
    """iOS apps migrate here: macOS on Apple silicon, where Xcode and the iOS Simulator run."""
    return sys.platform == "darwin" and host.native_cpu() == "arm64"


def words(platform: str | None) -> dict[str, str]:
    """The AI's goal texts that differ by the source platform (None: Android, a record made before the field), from
    agent/goal-<platform>.md: each runs from its `<!-- name -->` line to the next, its trailing line ends dropped. Line
    ends are \n whatever the checkout wrote (Windows' CRLF), as the goal files' readers make them."""
    text = (PKG / f"agent/goal-{platform or 'android'}.md").read_text(encoding="utf-8")
    parts = _BLOCK.split(text)
    return {k: v.rstrip("\n") for k, v in zip(parts[1::2], parts[2::2])}


def fill(goal: str, platform: str | None, original: bool = True) -> str:
    """A goal file with each `{name}` of words() in place, in one pass: other `{...}` (the paths, the description,
    JSON) are left for the caller, and a text put in is never read again. `original` False: a run that compares with
    the source code only, where each `<name>_none` text stands in for `<name>`."""
    w = words(platform)
    if not original:
        w |= {k.removesuffix("_none"): v for k, v in w.items() if k.endswith("_none")}
    return re.sub(r"\{(\w+)\}", lambda mo: w.get(mo[1], mo[0]), goal)


def recorded(m: Migration) -> str | None:
    """"android" or "ios" as the migration's record says; None for a record made before the field (Android then), or
    none harmonify can read."""
    try:
        value = layout.open(m.folder)[1].get("source_platform")
    except config.ConfigError:
        return None
    return value if value in ("android", "ios") else None
