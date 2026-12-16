"""What an Android project's build needs: the Gradle distribution its wrapper names, the Java that runs that
Gradle, the Java versions its toolchains ask for, and the Android SDK parts. Read from the files first (`read`), then
completed from Gradle's and AGP's own words when a build fails (`from_failure`, `java_from_failure`,
`toolchains_from_failure`): a part only a build failure names is installed and the build runs again."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from harmonify.android import project as gradle_files
from harmonify.android.project import SCRIPTS, _Code
from harmonify.android.withhold import _properties

WRAPPER = "gradle/wrapper/gradle-wrapper.properties"
DAEMON_JVM = "gradle/gradle-daemon-jvm.properties"  # Gradle 8.8+: the Java its daemon must run on
PACKAGE = r"(?:platforms;android-[\w.-]+|build-tools;\d[\w.-]*|ndk;\d[\d.]*|cmake;\d[\d.]*)"


@dataclass(frozen=True)
class Needs:
    gradle_url: str | None  # the wrapper's distributionUrl; None: the project has no wrapper
    gradle_sha256: str | None  # its distributionSha256Sum
    java: int  # the major that runs this Gradle
    toolchains: frozenset[int]  # majors the build's Java toolchains ask for
    packages: frozenset[str]  # Android SDK package paths ("platforms;android-34", "build-tools;34.0.0")


def gradle_java(version: str) -> int:
    """The Java major that runs Gradle `version`: 17 for 7.3 and later, 11 for 5.0-7.2, 8 before."""
    nums = tuple(int(n) for n in re.findall(r"\d+", version)[:2]) or (0,)
    return 17 if nums >= (7, 3) else 11 if nums >= (5,) else 8


def _snap(root: Path | gradle_files.Snapshot) -> gradle_files.Snapshot:
    return root if isinstance(root, gradle_files.Snapshot) else gradle_files.snapshot(root)


def _wrapper(root: Path | gradle_files.Snapshot) -> tuple[str | None, str | None]:
    props = {k: v for k, v, _ in _properties(_snap(root).read(WRAPPER)) if k}
    return props.get("distributionUrl") or None, props.get("distributionSha256Sum") or None


def _catalog_versions(snap: gradle_files.Snapshot) -> dict[str, str]:
    """Every `[versions]` entry of the root's version catalogs, keys with `.`, `-` and `_` all read as `.`."""
    out: dict[str, str] = {}
    folder = snap.confine("gradle")  # never listed through a link leading out
    if folder is None:
        raise gradle_files.Linked(snap.leaving("gradle") or "gradle")
    if folder == gradle_files.MISSING or snap.kinds.get(folder) != "dir":
        return out
    for name in (n for n in snap.children.get(folder, ()) if n.endswith(".versions.toml")):
        text = snap.read(f"gradle/{name}")  # a project.Linked (a ValueError) must never be swallowed
        try:
            versions = tomllib.loads(text).get("versions", {})
        except (tomllib.TOMLDecodeError, ValueError):
            continue
        for k, v in versions.items() if isinstance(versions, dict) else ():
            if isinstance(v, str):
                out[re.sub(r"[-_]", ".", k)] = v
    return out


def _assigned(snap: gradle_files.Snapshot) -> dict[str, str]:
    """Names given a plain value in the root's build files and gradle.properties (`ext.compileSdkVersion = 34`,
    `ext { buildTools = "34.0.0" }`, `val compileSdk = 34`, `compileSdk=34`): what a module's `rootProject.ext.x`
    or `x` reads."""
    out = {k: v.strip() for k, v, _ in _properties(snap.read("gradle.properties")) if k}
    texts = [snap.read(s) for s in SCRIPTS] + [snap.read(r) for r in _files(snap, "buildSrc", (".kt", ".kts", ".gradle"))]
    for text in texts:
        for m in re.finditer(r"""(?:\bext\.|\bval\s+|\bvar\s+|\bdef\s+|^\s*)([A-Za-z_]\w*)\s*[=:]\s*["']?([\w.-]+)["']?""",
                             _Code(text).text, re.M):
            out.setdefault(m[1], m[2])
    return out


def _counts(snap: gradle_files.Snapshot, rel: str) -> bool:
    """A file to read: any path that leads out (which `read` then refuses whatever is out there), else a regular file
    inside. A broken link inside counts as missing. Decided on the snapshot alone."""
    return snap.outside(rel) or snap.is_file(rel)


def _files(snap: gradle_files.Snapshot, sub: str, suffixes: tuple[str, ...], limit: int = 2000) -> list[str]:
    """The source files under `sub` (buildSrc, build-logic) as written, outside folders named build and the folders the
    snapshot left out, in the scan's order (a folder's entries, then its sub-folders). A linked folder below is never
    entered; `sub` itself linked out raises project.Linked naming the link only (the text reaches the agent)."""
    if link := snap.leaving(sub):
        raise gradle_files.Linked(link)
    out: list[str] = []
    at = snap.confine(sub)
    if at is None or at == gradle_files.MISSING or snap.kinds.get(at) != "dir":
        return out
    stack = [(at, sub)]
    while stack:
        real, written = stack.pop()
        subs = []
        for n in snap.children.get(real, ()):
            r, w = f"{real}/{n}" if real else n, f"{written}/{n}"
            if snap.kinds[r] == "dir" and n != "build" and r not in snap.skip:
                subs.append((r, w))
            if n.endswith(suffixes) and _counts(snap, w):  # a link to a folder is judged like any other link
                out.append(w)
                if len(out) >= limit:
                    return out
        stack.extend(reversed(subs))
    return out


def _resolve(expr: str, catalog: dict[str, str], names: dict[str, str]) -> str | None:
    """A value expression's plain value: a literal, a catalog version (`libs.versions.x.get()`), or a name given a
    value elsewhere (`rootProject.ext.x`, `Versions.x`, `x`); None when it can't be told."""
    expr = expr.strip().rstrip(";").strip()
    if m := re.fullmatch(r"""["']?([\w.-]+)["']?""", expr):
        if re.fullmatch(r"[\w.-]*\d[\w.-]*", m[1]) and not re.search(r"[A-Za-z_]\w*\.", m[1]):
            return m[1]
    if m := re.search(r"\bversions\.(\w+(?:\.\w+)*?)(?=\.get\(\)|\.toInt|[^\w.]|$)", expr):
        key = re.sub(r"[-_]", ".", m[1])
        if key in catalog:
            return catalog[key]
    if m := re.search(r"([A-Za-z_]\w*)\s*(?:\)|\.toInteger\(\)|\.toInt\(\)|as\s+\w+)?\s*$", expr):
        if (v := names.get(m[1])) is not None:
            return v
    if m := re.search(r"""\[\s*["']([\w.]+)["']\s*\]""", expr):
        return names.get(m[1])
    return None


def _values(code: _Code, key: str) -> list[str]:
    """Each value expression set for `key` (`key 34`, `key = 34`, `key(34)`, `key "x"`), to the end of its line."""
    out = []
    for m in code.find(rf"(?<![\w.]){key}\b\s*(?:=|\(|(?=[\s\"']))"):
        line_end = code.text.find("\n", m.end())
        out.append(code.text[m.end():line_end if line_end != -1 else None].strip().rstrip(")").strip())
    return out


def read(root: Path | gradle_files.Snapshot, agent: bool = False) -> Needs:
    """What the project at `root` needs, from its files (`original/` at step 6b, `build-copy/` at step 3), read once
    into a project.Snapshot and decided on it alone. A build file that is a link out of `root` raises project.Linked
    (never read as empty). `agent`: `root` is agent-written (build-copy/): project.scan checks all of it first, so what
    the agent sees never depends on an outside path, nor on a change after the snapshot."""
    snap = _snap(root)
    if agent:
        gradle_files.scan(snap)
    url, sha = _wrapper(snap)
    from harmonify.toolchain import gradle

    try:
        java = gradle_java(gradle.version(url)) if url else 17
    except ValueError:
        java = 17
    daemon = {k: v for k, v, _ in _properties(snap.read(DAEMON_JVM)) if k}.get("toolchainVersion", "")
    if re.fullmatch(r"\d+", daemon.strip()):  # the project names the Java Gradle runs on
        java = int(daemon)
    catalog, names = _catalog_versions(snap), _assigned(snap)
    packages: set[str] = set()
    toolchains: set[int] = set()
    sdk_found = False
    folders = [rel for _, folder in gradle_files._modules(snap.root, snap) if (rel := snap.rel(folder)) is not None]
    scripts = [w for rel in folders for w in (f"{rel}/{s}" for s in SCRIPTS) if _counts(snap, w)]
    for script in scripts:
        code = _Code(snap.read(script))
        native = bool(code.find(r"(?<![\w.])externalNativeBuild\b"))
        minor = next((v for expr in _values(code, "compileSdkMinor") if (v := _resolve(expr, catalog, names))), None)
        for key in ("compileSdkVersion", "compileSdk"):
            for expr in _values(code, key):
                if v := _resolve(expr, catalog, names):
                    packages.add(platform(v, minor))
                    sdk_found = True
        for body in code.blocks("compileSdk"):  # AGP 9: compileSdk { version = release(36) { minorApiLevel = 1 } }
            if m := re.search(r"release\s*\(\s*(\d+)", body.text):
                level = re.search(r"\bminorApiLevel\s*(?:=|\.set\s*\()?\s*(\d+)", body.text)
                packages.add(platform(m[1], level[1] if level else minor))
                sdk_found = True
        for expr in _values(code, "buildToolsVersion"):
            if v := _resolve(expr, catalog, names):
                packages.add(f"build-tools;{v}")
        if native:
            for expr in _values(code, "ndkVersion"):
                if v := _resolve(expr, catalog, names):
                    packages.add(f"ndk;{v}")
            for cmake in code.blocks("cmake"):
                for expr in _values(cmake, "version"):
                    if v := _resolve(expr, catalog, names):
                        packages.add(f"cmake;{v}")
    for path in [*scripts, *_files(snap, "buildSrc", (".kt", ".kts", ".gradle")),
                 *_files(snap, "build-logic", (".kt", ".kts", ".gradle"))]:
        toolchains |= toolchain_majors(snap.read(path))
    if not sdk_found:  # set in a convention plugin's code: the catalog's own compileSdk version, if it has one
        for key in ("compileSdk", "android.compileSdk", "compileSdkVersion", "androidCompileSdk"):
            if re.fullmatch(r"\d+", v := catalog.get(key, "")):
                packages.add(platform(v))
                break
    return Needs(url, sha, java, frozenset(toolchains), frozenset(packages))


def platform(api: str, minor: str | None = None) -> str:
    """The SDK platform AGP builds against. From API 37 Google publishes each only with its minor level
    (platforms;android-37.0, 37.1, ...) and AGP asks for that name (9.4.1: `compileSdk = 37` wants "android-37.0",
    `= 36` "android-36"); before it, only a minor level past 0 is named (android-36.1), so AGP's "android-36.0" is
    platforms;android-36. "android-37" is AGP's android-37.0 too; any other name stays as given."""
    m = re.fullmatch(r"(?:android-)?(\d+)(?:\.(\d+))?", api)
    if not m:
        return f"platforms;android-{api.removeprefix('android-')}"
    api, minor = m[1], m[2] or minor
    if int(api) >= 37 or (minor or "0") != "0":
        return f"platforms;android-{api}.{minor or 0}"
    return f"platforms;android-{api}"


def toolchain_majors(text: str) -> set[int]:
    """The Java majors a build file's toolchains ask for: `jvmToolchain(11)`, `JavaLanguageVersion.of(17)`."""
    found = re.findall(r"jvmToolchain\s*\(\s*(\d+)\s*\)|JavaLanguageVersion\.of\s*\(\s*(\d+)\s*\)", text)
    return {int(a or b) for a, b in found}


# each pattern pinned by a real failed build's recorded output in the tests

FAILURE = [
    re.compile(rf"\b({PACKAGE})"),  # "Failed to find Platform SDK with path: platforms;android-34", install lists
    re.compile(r"Failed to find target with hash string '(android-[\w.-]+)'"),
    re.compile(r"Failed to find Build Tools revision (\d[\w.-]*)"),
    re.compile(r"No version of NDK matched the requested version (\d[\d.]*)"),
    re.compile(r"Preferred NDK version is '(\d[\d.]*)'"),
    re.compile(r"CMake '?(\d[\d.]*)'? was not found"),
]
KINDS = ("", "platforms;", "build-tools;", "ndk;", "ndk;", "cmake;")


def from_failure(text: str) -> list[str]:
    """The SDK parts a failed build's output says are missing, in the order it names them; none for any other
    failure."""
    out: list[str] = []
    for pattern, kind in zip(FAILURE, KINDS):
        for m in pattern.finditer(text):
            part = kind + m[1].rstrip(".")  # "...version 21.0.6113669." ends its sentence
            if part.startswith("platforms;"):
                part = platform(part.removeprefix("platforms;"))
            if part not in out:
                out.append(part)
    return out


def java_from_failure(text: str) -> int | None:
    """The Java major a failure names: AGP's or Gradle's own ("Android Gradle plugin requires Java 17 to run", "Gradle
    requires JVM 17 or later to run"), or the source level javac refuses ("invalid source release: 21", "invalid target
    release: 21", "release version 21 not supported"; "1.8" is 8), which can also be one older than javac knows; a
    plugin or class built for a newer Java ("Dependency requires at least JVM runtime version 21", "class file has wrong
    version 65.0", "(class file version 65.0)": class file 65 is Java 21).
    build._more_parts takes it only when it is newer than the Java that failed."""
    m = re.search(r"requires Java (\d+) to run|Gradle requires JVM (\d+) or later to run|requires at least JVM runtime "
                  r"version (\d+)|invalid (?:source|target) release: (?:1\.)?(\d+)(?![.\d])|release version (\d+) not "
                  r"supported|class file (?:has wrong version|version) (\d+)\.0", text)
    if not m:
        return None
    return int(m[6]) - 44 if m[6] else int(next(g for g in m.groups() if g))  # class file 65 is Java 21


def toolchains_from_failure(text: str) -> set[int]:
    """The majors a toolchain or the daemon's Java criteria asked for and Gradle didn't find: Gradle 7's "No matching
    toolchains found for requested specification: {languageVersion=11, …}", 8 and 9's "Cannot find a Java
    installation on your machine (…) matching: {languageVersion=21, …}"."""
    return {int(n) for n in re.findall(r"(?:No matching toolchains found for requested specification:|Cannot find a "
                                       r"Java installation on your machine[^\n]*?matching:)\s*\{\s*languageVersion=(\d+)",
                                       text)}
