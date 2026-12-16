"""An Android project read as plain text: its root, the kinds harmonify refuses, its app modules, variants and app IDs,
and the app's label. Gradle is never run: it would execute the project's own build code and needs Java, the Android
SDK, the network and minutes per project. A file that can't be read or parsed means "not known", never an error."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import re
import stat
import sys
import tomllib
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from harmonify import config, terminal
from harmonify.system import host
from harmonify.system.files import is_link

SKIP = {".git", ".gradle", ".idea", ".hvigor", "oh_modules"}
XCODE_BUNDLES = (".xcodeproj", ".xcworkspace")  # beside one, DerivedData is Xcode's build output
SETTINGS = ("settings.gradle.kts", "settings.gradle")
SCRIPTS = ("build.gradle.kts", "build.gradle")
MAX_READ = 1 << 20  # per file: a project file larger than this is read only that far
APPLICATION = "com.android.application"
GRADLE_OUT = ("intermediates", "outputs", "tmp")
NOT_FLAVORS = {"all", "configureEach", "each", "forEach", "matching", "whenObjectAdded"}
# how the pick menu offers a variant: a phone app picked; a watch, TV or car app grey; an iOS extension's scheme
# (HIDDEN) or a Mac app (MAC) not shown. An unfinished migration of an extension's scheme still continues (it builds
# the iOS app); one of an UNSUPPORTED app never does
PICK, GREY, HIDDEN, MAC = "pick", "grey", "hidden", "mac"
UNSUPPORTED = (GREY, MAC)


def skip(folder: str | os.PathLike[str], names: list[str], *, ignore_probe_errors: bool = False) -> set[str]:
    """Version control, IDE and build output; `build` only where it is Gradle's output folder, `.build` only beside a
    Package.swift (SwiftPM's), `DerivedData` only beside an Xcode bundle. With `ignore_probe_errors`, a failed probe
    leaves that folder eligible for the walk."""
    here = Path(folder)
    out = {n for n in names if n in SKIP or n.endswith(".apk")}
    on_probe_error = contextlib.suppress(OSError) if ignore_probe_errors else contextlib.nullcontext()
    with on_probe_error:
        gradle = any((here / f).exists() for f in SCRIPTS)
        if "build" in names and (gradle or any((here / "build" / d).is_dir() for d in GRADLE_OUT)):
            out.add("build")
    with on_probe_error:
        if ".build" in names and (here / "Package.swift").is_file():  # a file: _mirror passes only the folders
            out.add(".build")
    if "DerivedData" in names and any(n.endswith(XCODE_BUNDLES) for n in names):
        out.add("DerivedData")
    return out


@dataclass(frozen=True)
class Variant:
    module: str  # Gradle path, ":app"
    name: str  # "debug", "freeDebug"
    app_id: str | None  # the flavor-level ID, without the build type's suffix; None when computed in code
    debug_suffix: str | None  # the debug build type's applicationIdSuffix, "" if none; None when not a literal
    version_name: str | None = None  # Gradle's versionName (defaultConfig's, or a flavor's) when a literal
    target: tuple[str, str] | None = None  # iOS: the app target's Xcode project (relative to the root) and name
    title: str | None = field(default=None, kw_only=True)  # an iOS app's name: its scheme is Xcode's word, not the user's
    offer: str = field(default=PICK, kw_only=True)  # PICK, GREY, HIDDEN (an iOS extension's scheme) or MAC

    def module_shown(self, project: str) -> str:
        """The module as the user knows it: Gradle's path, or the project's folder name for a one-module build."""
        return project if self.module == ":" else self.module

    def shown(self, project: str) -> str:
        """The pick menu's words: Gradle's own, `:app (freeDebug)`; an iOS app's name and bundle ID,
        `NetNewsWire (com.ranchero.NetNewsWire.iOS)`; a HIDDEN one its scheme, which tells it from the app's own."""
        if self.title and self.offer == HIDDEN:
            return f"{self.name} ({self.app_id or self.title})"
        if self.title:
            return f"{self.title} ({self.app_id or self.name})"
        return f"{self.module_shown(project)} ({self.name})"


@dataclass(frozen=True)
class Project:
    root: Path
    variants: tuple[Variant, ...]  # Gradle order, the launcher module's first
    label: str | None



class Linked(ValueError):
    """A build file harmonify reads under a project folder is (or is reached through) a link to a place outside that
    folder. `file`: the link itself (the first linked part of the path, with /), never a name beyond it: the text
    reaches the build-fix agent, which must learn nothing about the place the link points at."""

    def __init__(self, file: str, module: bool = False):
        super().__init__(f"{file} sets a module folder outside the project folder; harmonify builds no module there"
                         if module else f"{file} is a link to a place outside the project folder; harmonify reads no "
                         "build file through such a link")
        self.file = file


LINK_DEPTH = 40  # links followed in one path before it counts as outside (a loop included)
WALK_DEPTH = 200  # folders deeper than this are not walked (read as empty); shortcut: no Android project nests so deep
MAX_FILES = 5000  # build files whose bytes a snapshot keeps; shortcut: past it they read as empty, raise if one needs
MISSING = "missing"  # Snapshot.confine: the path cannot exist (a part after a missing part or a file), as the kernel says
OUTPUT_DIRS = (".gradle", ".kotlin")  # Gradle's and Kotlin's own, at the root and in every included build
MODULE_OUTPUTS = ("build", ".cxx")
_BUILD_SUFFIXES = (".gradle", ".kts", ".toml", ".properties")
_SOURCE_TOPS = ("buildSrc", "build-logic")


def _wanted(rel: str) -> bool:
    """A file whose bytes a snapshot keeps: build scripts, catalogs and properties; Kotlin under buildSrc/build-logic."""
    name = rel.rsplit("/", 1)[-1]
    return name.endswith(_BUILD_SUFFIXES) or (rel.split("/", 1)[0] in _SOURCE_TOPS and name.endswith(".kt"))


@dataclass(frozen=True)
class Snapshot:
    """A project folder read once, never following a link, as pure data: every decision about an agent-written folder
    (build-copy/) is made on this, so nothing looks at the live tree again and a swap after it changes no answer.
    Paths are relative with / ("" is the root)."""

    root: Path
    kinds: dict[str, str]  # "dir", "file", "link" or "other"
    links: dict[str, str]  # a link's own text, in walk order (a folder's entries before its sub-folders, sorted)
    children: dict[str, tuple[str, ...]]  # a walked folder's names; one not walked (left out, EACCES) has no entry
    data: dict[str, bytes]  # the first MAX_READ bytes of each build file (_wanted, or reached through a link)
    outputs: frozenset[str]  # the build output folders, existing or not: see `outputs`
    skip: frozenset[str]  # what the walk left out: outputs and harmonify's own .harmonify

    def confine(self, rel: Path | str) -> str | None:
        """Where `rel` really leads, on this data only: None when it leads out, MISSING when it cannot exist, else
        the inside path (which may not exist, as its last part only). Kernel semantics one part at a time: an inside
        link's text is walked on from the link's folder (`../common/x` included); an absolute link text, a `..` above
        the root, or more than LINK_DEPTH links is outside; any part after a missing part, a file, or into a folder
        the walk left out or couldn't read (EACCES) means MISSING."""
        if Path(rel).is_absolute():
            return None
        parts, at, depth = list(Path(rel).parts), [], 0
        while parts:
            part = parts.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not at:
                    return None
                at.pop()
                continue
            here = "/".join(at)
            nxt = f"{here}/{part}" if here else part
            if part not in self.children.get(here, ()):
                return "/".join([*at, part]) if not parts and here in self.children else MISSING
            if self.kinds[nxt] == "link":
                depth += 1
                text = self.links[nxt]
                if depth > LINK_DEPTH or os.path.isabs(text) or Path(text).drive:
                    return None
                parts[:0] = list(Path(text).parts)  # walked on from the link's own folder
                continue
            if parts and self.kinds[nxt] != "dir":
                return MISSING
            at.append(part)
        return "/".join(at)

    def outside(self, rel: Path | str) -> bool:
        return self.confine(rel) is None

    def is_file(self, rel: Path | str) -> bool:
        """`rel` leads to a regular file inside."""
        at = self.confine(rel)
        return at is not None and at != MISSING and self.kinds.get(at) == "file"

    def leaving(self, rel: Path | str) -> str:
        """The first part of `rel` that leads out, with / ("" when none): the link itself, never a name beyond it."""
        parts = Path(rel).parts
        return next(("/".join(parts[:i]) for i in range(1, len(parts) + 1) if self.outside(Path(*parts[:i]))), "")

    def first(self, folder: str, names: tuple[str, ...]) -> str | None:
        """The first of `names` in `folder` that is a file, or leads out (so `read` refuses it whatever is out there);
        a broken link inside never wins over a real file."""
        rels = (f"{folder}/{n}" if folder else n for n in names)
        return next((r for r in rels if self.outside(r) or self.is_file(r)), None)

    def read(self, rel: Path | str) -> str:
        """A build file's text; "" when missing or not a regular file. Linked when it leads out: never read as empty."""
        at = self.confine(rel)
        if at is None:
            raise Linked(self.leaving(rel) or Path(rel).as_posix())
        return self.data.get(at, b"").decode("utf-8-sig", "replace") if at != MISSING else ""  # -sig: a BOM is no text

    def rel(self, p: Path) -> str | None:
        """`p` (under `root` as written) relative to it; None when it isn't written under it at all."""
        try:
            return p.relative_to(self.root).as_posix()
        except ValueError:
            return None


@dataclass(frozen=True)
class Entry:
    """One entry walk_beneath found: `kind` "dir", "file", "link" or "other"; `text` a link's own text; `data` a file's
    first bytes when asked for and readable; `size` and `mtime_ns` the entry's own lstat (never a link's target)."""

    rel: str
    kind: str
    text: str = ""
    data: bytes | None = None
    size: int = 0
    mtime_ns: int = 0


def walk_beneath(root: Path, enter: Callable[[str], bool], read: Callable[[str, int], bool], limit: int,
                 listed: Callable[[str, tuple[str, ...]], None] | None = None) -> Iterator[Entry]:
    """Every entry under `root`, relative with /, a folder's entries (sorted) before its sub-folders. The one walker of
    an agent-written folder: on POSIX by descriptor with dir_fd and O_NOFOLLOW, so no link is ever followed and a swap
    during the walk is never followed either. Windows: by path, a link or junction never entered (shortcut: a by-handle
    walk would close the swap window). `listed(rel, names)` runs once a folder is listed, before its sub-folders."""
    from harmonify.system import files

    posix = os.name != "nt"
    dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_BINARY", 0)

    def take(fd: int) -> bytes | None:
        with os.fdopen(fd, "rb") as f:
            return f.read(limit) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None

    def walk(rel: str, here: int | Path, depth: int) -> Iterator[Entry]:
        try:
            entries = sorted(os.scandir(here), key=lambda e: e.name)
        except OSError:  # not walked: anything below it is missing
            return
        if listed is not None:
            listed(rel, tuple(e.name for e in entries))
        subs = []
        for e in entries:
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                st = e.stat(follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode) or (not posix and files.is_link(Path(here) / e.name)):
                    found = Entry(r, "link", os.readlink(e.name, dir_fd=here) if posix else os.readlink(e.path),
                                  size=st.st_size, mtime_ns=st.st_mtime_ns)
                elif stat.S_ISDIR(st.st_mode):
                    found = Entry(r, "dir")
                    subs.append((r, e.name))
                elif stat.S_ISREG(st.st_mode):
                    data = None
                    if read(r, st.st_size):  # asked with its size first: a file too big is never read
                        with contextlib.suppress(OSError):
                            data = take(os.open(e.name, fflags, dir_fd=here) if posix else os.open(e.path, fflags))
                    found = Entry(r, "file", data=data, size=st.st_size, mtime_ns=st.st_mtime_ns)
                else:
                    found = Entry(r, "other", size=st.st_size, mtime_ns=st.st_mtime_ns)
            except OSError:  # gone, or changed since the listing: nothing readable
                found = Entry(r, "other")
            yield found
        for r, name in subs:
            if depth >= WALK_DEPTH or not enter(r):
                continue
            try:
                sub = os.open(name, dflags, dir_fd=here) if posix else Path(here) / name
            except OSError:  # EACCES, or swapped since the listing: not walked
                continue
            try:
                yield from walk(r, sub, depth + 1)
            finally:
                if isinstance(sub, int):
                    os.close(sub)

    try:
        top = files.open_root(root, follow=True)  # build-copy/ is pinned: never through a link, Replaced if swapped
    except OSError:  # no folder there: nothing in it
        return
    try:
        yield from walk("", top, 0)
    finally:
        if isinstance(top, int):
            os.close(top)


def snapshot(root: Path) -> Snapshot:
    """`root` read once into a Snapshot. Never walks into the build output or .harmonify; a folder it can't open
    (EACCES) is not walked, so anything below it is MISSING."""
    from harmonify.system import files

    scripts = {*SCRIPTS, *SETTINGS}
    kinds: dict[str, str] = {"": "dir"}
    links: dict[str, str] = {}
    children: dict[str, tuple[str, ...]] = {}
    data: dict[str, bytes] = {}
    outs: set[str] = set(OUTPUT_DIRS)
    skip: set[str] = {".harmonify"}

    def listed(rel: str, names: tuple[str, ...]) -> None:
        children[rel] = names
        if scripts & set(names) or (rel == "buildSrc" and scripts & set(children.get("", ()))):  # buildSrc: always
            outs.update(f"{rel}/{d}" if rel else d for d in (*MODULE_OUTPUTS, *OUTPUT_DIRS))

    def enter(rel: str) -> bool:
        if rel in outs or rel in skip:
            skip.add(rel)
            return False
        return True

    for e in walk_beneath(root, enter, lambda r, _: _wanted(r) and len(data) < MAX_FILES, MAX_READ, listed):
        kinds[e.rel] = e.kind
        if e.kind == "link":
            links[e.rel] = e.text
        elif e.data is not None:
            data[e.rel] = e.data
    base = root if files.pinned(root) else Path(os.path.realpath(root))  # pinned: checked at every open
    fflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_BINARY", 0)

    def take(fd: int) -> bytes | None:
        with os.fdopen(fd, "rb") as f:
            return f.read(MAX_READ) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None

    snap = Snapshot(root, kinds, links, children, data, frozenset(outs), frozenset(outs | skip))
    for r in links:  # build files reached through an inside link: their bytes too, opened beneath, never through a link
        at = snap.confine(r)
        if not at or at == MISSING:
            continue
        need, folders = [at] if _wanted(r) and kinds.get(at) == "file" else [], []
        if kinds.get(at) == "dir" and r.split("/", 1)[0] in _SOURCE_TOPS:  # a linked buildSrc or a folder in it
            folders.append(at)
        while folders:
            d = folders.pop()
            for n in children.get(d, ()):
                f = f"{d}/{n}"
                if kinds[f] == "dir":
                    folders.append(f)
                elif kinds[f] == "file" and n.endswith((".kt", ".kts", ".gradle")):
                    need.append(f)
        for f in need:
            if f not in data and len(data) < MAX_FILES:
                with contextlib.suppress(OSError):
                    if (got := take(files.open_beneath(base, f, fflags))) is not None:
                        data[f] = got
    return snap


def outputs(root: Path) -> list[str]:
    """The build output folders, relative: `build`, `.cxx` (native code), `.gradle` and `.kotlin` beside each build or
    settings script (by name: decided on inside names only), the root's `.gradle` and `.kotlin`, and buildSrc's when the
    root has a script (Gradle builds it, script or not). Never every folder named build (`src/main/java/x/build/` is
    code)."""
    return sorted(snapshot(root).outputs)


def scan(snap: Snapshot) -> None:
    """The up-front check of an agent-written folder (build-copy/), on its snapshot: Linked(<the link's own path>) for
    the first link (to a file or a folder, or dangling; a Windows junction too) that leads out, and Linked(<the settings
    file>, module=True) for a module folder the settings set outside it. Decided on the snapshot alone: the same answer
    whatever is outside and whatever changes after the snapshot. Links that stay inside (or cannot exist) are fine."""
    for r in snap.links:
        if snap.outside(r):
            raise Linked(r)
    settings = snap.first("", SETTINGS)
    for _, folder in _modules(snap.root, snap):
        if (rel := snap.rel(folder)) is None or snap.outside(rel):
            raise Linked(settings or "settings.gradle", module=True)


def _read(path: Path) -> str:
    """At most MAX_READ bytes of a regular file, decoded with replacement; "" when missing or not a regular file (a
    FIFO in an untrusted project must not hang the read). Agent-written folders are read through a Snapshot instead."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        return os.read(fd, MAX_READ).decode("utf-8-sig", "replace")  # -sig: a BOM (libs.versions.toml) is no text
    except OSError:
        return ""
    finally:
        os.close(fd)


_STRING = r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
_TOKENS = re.compile(rf"{_STRING}|//[^\n]*|/\*[\s\S]*?\*/")
_STRINGS = re.compile(_STRING)
_LITERAL = re.compile(r"""(["'])([^"'\\\n$]*)\1""")
_SET = r"""\b(?:\s*=\s*|\s*\(\s*|\s*(?=["'])|[ \t]+(?=[\w$]))"""  # key = v, key(v), key "v", key v (Groovy)


class _Code:
    """A Gradle script without comments, and the same text with every string's inside masked (same length), so
    braces and keywords inside strings never count."""

    def __init__(self, text: str):
        self.text = _TOKENS.sub(lambda m: m[0] if m[0][0] in "\"'" else " " * len(m[0]), text)
        self.masked = _STRINGS.sub(lambda m: m[0][0] + "_" * (len(m[0]) - 2) + m[0][-1], self.text)

    def _sub(self, start: int, end: int) -> _Code:
        c = object.__new__(_Code)
        c.text, c.masked = self.text[start:end], self.masked[start:end]
        return c

    def find(self, pattern: str) -> list[re.Match[str]]:
        """Matches of `pattern` in the text that start outside strings."""
        return [m for m in re.finditer(pattern, self.text) if self.masked[m.start()] == m.string[m.start()]]

    def depth(self, pos: int) -> int:
        return self.masked.count("{", 0, pos) - self.masked.count("}", 0, pos)

    def block(self, open_brace: int) -> _Code:
        """The body of the block whose `{` is at `open_brace`."""
        depth, i = 1, open_brace + 1
        while i < len(self.masked) and depth:
            depth += {"{": 1, "}": -1}.get(self.masked[i], 0)
            i += 1
        return self._sub(open_brace + 1, i - 1 if depth == 0 else i)

    def blocks(self, head: str, top: bool = False) -> list[_Code]:
        """The bodies of every `head {…}` block (`top`: only those at this level)."""
        return [self.block(m.end() - 1) for m in self.find(rf"(?<![\w.]){head}\s*\{{")
                if not top or self.depth(m.start()) == 0]

    def value(self, key: str) -> tuple[bool, str | None]:
        """(found, value) of the first top-level `key = "…"` / `key "…"` / `key("…")`: the value when it is a plain
        string literal, else None (a variable, a template, an expression)."""
        for m in self.find(rf"(?<![\w.]){key}{_SET}"):
            if self.depth(m.start()):
                continue
            lit = _LITERAL.match(self.text, m.end())
            if lit and re.match(r"\s*(\)|;|\}|\n|$)", self.text[lit.end():]):
                return True, lit[2]
            return True, None
        return False, None



def _catalogs(root: Path) -> dict[str, dict[str, str]]:
    """Plugin aliases of the root's version catalogs: {catalog name: {alias with dots: plugin id}}."""
    out: dict[str, dict[str, str]] = {}
    with contextlib.suppress(OSError):
        for toml in sorted((root / "gradle").glob("*.versions.toml")):
            try:
                plugins = tomllib.loads(_read(toml)).get("plugins", {})
            except (tomllib.TOMLDecodeError, ValueError):
                continue
            ids = {}
            for alias, spec in plugins.items() if isinstance(plugins, dict) else ():
                pid = spec.get("id") if isinstance(spec, dict) else spec.split(":")[0] if isinstance(spec, str) else None
                if isinstance(pid, str):
                    ids[re.sub(r"[-_]", ".", alias)] = pid
            out[toml.name.split(".")[0]] = ids
    return out


_APPLY_FALSE = re.compile(r"""\s*(?:version\s*\(?\s*["'][^"']*["']\s*\)?\s*)?\.?\s*apply\s*\(?\s*false""")


def _plugins(code: _Code, catalogs: dict[str, dict[str, str]]) -> set[str]:
    """The plugin ids a script applies: by id, by a catalog alias, or by `apply plugin:`; never one declared with
    `apply false` (a root script naming the plugins of its modules)."""
    found = set()
    for m in code.find(r"""(?<![\w.])id\s*\(?\s*["']([\w.-]+)["']\s*\)?"""):
        if not _APPLY_FALSE.match(code.text, m.end()):
            found.add(m[1])
    for m in code.find(r"(?<![\w.])alias\s*\(?\s*(\w+)\.plugins\.([\w.]+)\s*\)?"):
        if not _APPLY_FALSE.match(code.text, m.end()) and (pid := catalogs.get(m[1], {}).get(m[2])):
            found.add(pid)
    found |= {m[1] for m in code.find(r"""apply\s*\(?\s*plugin\s*[:=]\s*["']([\w.-]+)["']""")}
    return found


def _walk(top: Path, limit: int = 5000) -> list[Path]:
    """Files under `top`, without build output and hidden folders; at most `limit`."""
    out: list[Path] = []
    for d, dirs, names in os.walk(top):
        dirs[:] = sorted(n for n in dirs if n not in SKIP and n != "build" and not n.startswith(".")
                         and not is_link(os.path.join(d, n)))  # a junction is entered by os.walk
        out += (Path(d) / n for n in sorted(names))
        if len(out) >= limit:
            break
    return out[:limit]


def _conventions(root: Path) -> set[str]:
    """The ids of the project's own convention plugins (buildSrc and included builds) that apply
    com.android.application, directly or through another of them: such a module is an app module too."""
    tops = [root / "buildSrc"]
    if settings := _first(root, SETTINGS):
        tops += [root / m[2] for m in _Code(_read(settings)).find(
            r"""(?<![\w.])includeBuild\s*\(?\s*(["'])([^"'$]+)\1""")]
    sources: dict[str, set[str]] = {}  # plugin id -> the ids its source applies
    catalogs = _catalogs(root)
    for top in (t for t in tops if t.is_dir()):
        files = _walk(top)
        classes = {p.stem: p for p in files if p.suffix in (".kt", ".java", ".groovy")}
        for p in files:
            if p.name in SCRIPTS:  # gradlePlugin { plugins { register("x") { id = "…"; implementationClass = "…" } } }
                for body in _Code(_read(p)).blocks(r"(?:register|create)\s*\(\s*[\"'][\w.-]+[\"']\s*\)"):
                    pid, cls = _register_id(body, catalogs), body.value("implementationClass")[1]
                    if pid and cls and (src := classes.get(cls.rsplit(".", 1)[-1])):
                        sources[pid] = _applied(_Code(_read(src)), catalogs)
            elif p.name.endswith((".gradle.kts", ".gradle")) and "src" in p.relative_to(top).parts:
                # a precompiled script plugin, named by its file
                sources[p.name.removesuffix(".kts").removesuffix(".gradle")] = _plugins(_Code(_read(p)), catalogs)
    known = {APPLICATION}
    while new := {pid for pid, applied in sources.items() if pid not in known and applied & known}:
        known |= new
    return known - {APPLICATION}


# a catalog plugin's id: `.get().pluginId`, its getter, or a build logic's own helper on the provider
# (`fun Provider<PluginDependency>.getPluginId()`)
PLUGIN_ID = r"(?:\.get\(\))*\.(?:pluginId\b|getPluginId\(\))"


def _register_id(body: _Code, catalogs: dict[str, dict[str, str]]) -> str | None:
    """The id a `register("x") { id = … }` block gives its plugin: a literal, or a catalog alias
    (`libs.plugins.x.get().pluginId`, `libs.findPlugin("x").get().get().pluginId`)."""
    if pid := body.value("id")[1]:
        return pid
    for m in body.find(rf"""(?<![\w.])id{_SET}(\w+)\.(?:plugins\.([\w.]+?)|findPlugin\(\s*["']([\w.-]+)["']\s*\))"""
                       r"(?:\.get\(\))+\.pluginId"):
        if not body.depth(m.start()):
            return catalogs.get(m[1], {}).get(m[2] or re.sub(r"[-_]", ".", m[3]))
    return None


def _applied(code: _Code, catalogs: dict[str, dict[str, str]]) -> set[str]:
    """The plugin ids a convention plugin's class applies: `apply(plugin = "…")`, `pluginManager.apply("…")`,
    `apply("…")` inside `with(pluginManager)`, by id or through a catalog (`libs.plugins.x.get().pluginId`,
    `libs.findPlugin("x").get().get().pluginId`). A mere mention (`hasPlugin("…")`) doesn't count."""
    head = r"""(?<![\w.])(?:\w+\.)*apply\s*\(\s*(?:plugin\s*=\s*)?"""  # target.pluginManager.apply(
    found = {m[2] for m in code.find(head + r"""(["'])([\w.-]+)\1""")}
    for m in code.find(head + r"(\w+)\.plugins\.([\w.]+?)" + PLUGIN_ID):
        found.add(catalogs.get(m[1], {}).get(m[2], ""))
    for m in code.find(head + r"""(\w+)\.findPlugin\(\s*["']([\w.-]+)["']\s*\)"""):
        found.add(catalogs.get(m[1], {}).get(re.sub(r"[-_]", ".", m[2]), ""))
    return (found | _plugins(code, catalogs)) - {""}



def _first(folder: Path, names: tuple[str, ...]) -> Path | None:
    """The first of `names` in `folder` that is a file (the user's project; agent-written folders: Snapshot.first)."""
    return next((folder / n for n in names if (folder / n).is_file()), None)


def _modules(root: Path, snap: Snapshot | None = None) -> list[tuple[str, Path]]:
    """(Gradle path, folder) of the root and every included module, in the settings file's order. `snap`: the settings
    file read from the snapshot of the agent-written `root` (Linked for a link out of it)."""
    out = [(":", root)]
    if snap is not None:
        if (rel := snap.first("", SETTINGS)) is None:
            return out
        code = _Code(snap.read(rel))
    elif (settings := _first(root, SETTINGS)) is not None:
        code = _Code(_read(settings))
    else:
        return out
    dirs = {m[1]: root / m[2] for m in code.find(
        r"""project\(\s*["'](:[\w:.-]+)["']\s*\)\.projectDir\s*=\s*(?:new\s+)?[Ff]ile\(\s*"""
        r"""(?:(?:rootDir|settingsDir|rootProject\.projectDir)\s*,\s*)?["']([^"'$]+)["']\s*\)""")}
    for m in code.find(r"(?<![\w.])include\b\s*(\()?"):
        if m[1]:
            args = _paren(code.text, m.end() - 1)
        else:  # Groovy: up to a line that doesn't end with a comma
            end = m.end()
            while (nl := code.text.find("\n", end)) != -1 and code.text[end:nl].rstrip().endswith(","):
                end = nl + 1
            args = code.text[m.end():nl if nl != -1 else len(code.text)]
        for lit in _LITERAL.finditer(args):
            path = ":" + lit[2].strip(":")
            if path != ":" and path not in (p for p, _ in out):
                out.append((path, dirs.get(path, root.joinpath(*path.strip(":").split(":")))))
    return out


def _paren(text: str, open_paren: int) -> str:
    depth, i = 1, open_paren + 1
    while i < len(text) and depth:
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        i += 1
    return text[open_paren + 1:i - 1]


def _manifests(folder: Path) -> list[tuple[str, Path]]:
    """The module's manifests, each with its source set: src/main first, then the other source sets, then one at the
    module's top (old layouts that set manifest.srcFile: main's)."""
    found = [("main", folder / "src/main/AndroidManifest.xml")]
    with contextlib.suppress(OSError):
        found += sorted((p.parent.name, p) for p in (folder / "src").glob("*/AndroidManifest.xml")
                        if p.parent.name != "main")
    found.append(("main", folder / "AndroidManifest.xml"))
    return [(name, p) for name, p in found if p.is_file()]


def _launcher(manifest: str) -> bool:
    return "android.intent.action.MAIN" in manifest and "android.intent.category.LAUNCHER" in manifest


OTHER_DEVICES = {"android.hardware.type.watch", "android.hardware.type.automotive", "android.software.leanback"}


def _phone(manifests: list[str]) -> bool:
    """A variant's manifests (lowest priority first, as Gradle merges them) require no watch, car or TV. As Android's
    manifest merger has it, a feature is required when any declaration of it is: no android:required, or "true" (a
    phone app that also takes a TV says required="false"). A later tag marked tools:node="remove" takes the earlier
    ones out; one marked tools:node="replace" or tools:replace="android:required" stands for them. A TV app may not
    require a TV, but only the TV's launcher opens it."""
    if any("category.LEANBACK_LAUNCHER" in text for text in manifests) and not any(map(_launcher, manifests)):
        return False
    required: dict[str, bool] = {}
    for text in manifests:
        # an unclosed comment or tag ends at the text's end: the text is read once
        for tag in re.findall(r"<uses-feature\b[^>]*", re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.S)):
            name = re.search(r"""\bname\s*=\s*["']([^"']+)""", tag)
            if not name or (feature := name[1].strip()) not in OTHER_DEVICES:
                continue
            said = re.search(r"""\brequired\s*=\s*["']\s*(\w+)""", tag)
            needs = not (said and said[1].lower() == "false")
            if re.search(r"""\bnode\s*=\s*["']\s*remove""", tag):
                required[feature] = False
            elif re.search(r"""\bnode\s*=\s*["']\s*replace|\breplace\s*=\s*["'][^"']*\brequired""", tag):
                required[feature] = needs
            else:
                required[feature] = required.get(feature, False) or needs
    return not any(required.values())


@dataclass(frozen=True)
class _Module:
    path: str
    folder: Path
    code: _Code
    applies: bool  # applies com.android.application itself (not through a convention plugin)
    manifests: tuple[str, ...]
    sets: tuple[str, ...]  # each manifest's source set (main, a flavor, debug, ...)


def _app_modules(root: Path) -> list[_Module]:
    """The app modules, those with a launcher screen first: a script that applies com.android.application, one of the
    project's own convention plugins that does, or that declares an applicationId (a convention plugin applies it)."""
    catalogs, conventions, found = _catalogs(root), _conventions(root), []
    for path, folder in _modules(root):
        script = _first(folder, SCRIPTS)
        if script is None:
            continue
        code = _Code(_read(script))
        plugins = _plugins(code, catalogs)
        applies = APPLICATION in plugins
        if applies or plugins & conventions or code.find(rf"(?<![\w.])applicationId{_SET}"):
            listed = _manifests(folder)
            found.append(_Module(path, folder, code, applies, tuple(_read(p) for _, p in listed),
                                 tuple(name for name, _ in listed)))
    return sorted(found, key=lambda m: not any(map(_launcher, m.manifests)))  # stable: Gradle order otherwise


def app_modules(root: Path) -> dict[str, Path]:
    """The project's app modules: Gradle path to folder (":" the root itself for a one-project app build)."""
    return {m.path: m.folder for m in _app_modules(root)}


def app_folders(root: Path) -> list[Path]:
    """The folders of the project's app modules (the root itself for a one-project app build)."""
    return list(app_modules(root).values())



def _dimensions(code: _Code) -> list[str]:
    out: list[str] = []
    for m in code.find(r"(?<![\w.])flavorDimensions\b"):
        end = code.text.find("\n", m.end())
        line = code.text[m.end():end if end != -1 else None]
        out += [lit[2] for lit in _LITERAL.finditer(line) if lit[2] not in out]
    return out


@dataclass(frozen=True)
class _Flavor:
    name: str
    dimension: str | None
    app_id: tuple[bool, str | None]
    suffix: tuple[bool, str | None]
    version: tuple[bool, str | None]


def _flavors(code: _Code) -> list[_Flavor]:
    out = []
    for body in code.blocks("productFlavors"):
        named = [(m[2], m.end() - 1) for m in body.find(
            r"""(?<![\w.])(?:create|register|getByName|maybeCreate|named)\s*\(\s*(["'])([\w-]+)\1\s*\)\s*\{""")]
        named += [(m[1], m.end() - 1) for m in body.find(r"(?<![\w.\"'])([A-Za-z_]\w*)\s*\{")
                  if m[1] not in NOT_FLAVORS and m[1] not in ("create", "register", "getByName", "maybeCreate", "named")]
        for name, brace in sorted(named, key=lambda n: n[1]):
            if body.depth(brace) != 0:
                continue
            flavor = body.block(brace)
            dim = flavor.value("dimension")[1] or flavor.value("setDimension")[1]
            out.append(_Flavor(name, dim, flavor.value("applicationId"), flavor.value("applicationIdSuffix"),
                               flavor.value("versionName")))
    return out


def _debug_suffix(code: _Code, convention: bool) -> str | None:
    """The debug build type's applicationIdSuffix literal; None when it is set in a way this text can't read (not a
    literal, inside an `if`, or by a convention plugin); "" when none is seen. "" is never proof there is none: the
    APK match treats it like None (apk_variants)."""
    for types in code.blocks("buildTypes"):
        for body in types.blocks(r"(?:debug|(?:getByName|named|maybeCreate|create)\s*\(\s*[\"']debug[\"']\s*\))",
                                 top=True):
            found, value = body.value("applicationIdSuffix")
            if found:
                return value
            if body.find(r"(?<![\w.])applicationIdSuffix\b"):  # nested (an if), or an expression
                return None
    return None if convention else ""


def _package(manifests: tuple[str, ...]) -> str | None:
    for text in manifests:
        if m := re.search(r"""<manifest\b[^>]*?\spackage\s*=\s*["']([\w.]+)["']""", text):
            return m[1]
    return None


def _combos(code: _Code) -> list[tuple[_Flavor, ...]]:
    """The module's flavor combinations: one flavor of each dimension, the dimensions in their declared order."""
    flavors, dims = _flavors(code), _dimensions(code)
    groups: list[list[_Flavor]] = [[f for f in flavors if f.dimension == d or (len(dims) == 1 and f.dimension is None)]
                                   for d in dims]
    if rest := [f for f in flavors if not any(f in g for g in groups)]:
        groups.append(rest)
    # Gradle keeps flavors by name; AGP combines the dimensions in their declared order
    return list(itertools.product(*[sorted(g, key=lambda f: f.name) for g in groups if g]))


def _joined(names: list[str]) -> str:
    return names[0] + "".join(n[:1].upper() + n[1:] for n in names[1:]) if names else ""


def flavors(root: Path, module: str, variant: str) -> tuple[str, ...]:
    """The flavors of a module's variant as its build file declares them, the first dimension's first (googlePlay and
    demo for googlePlayDemoDebug); () for a variant without one, or whose flavors the build file doesn't show."""
    best: list[str] = []
    for m in _app_modules(root):
        for combo in _combos(m.code) if m.path == module else ():
            names = [f.name for f in combo]
            joined = _joined(names)
            if variant.startswith(joined) and variant[len(joined):len(joined) + 1].isupper() and len(joined) > len(_joined(best)):
                best = names
    return tuple(best)


def _variants(module: _Module) -> list[Variant]:
    code = module.code
    found, base = next((d.value("applicationId") for d in code.blocks("defaultConfig") if d.value("applicationId")[0]),
                       (False, None))
    if not found and module.applies:  # a convention plugin may set the applicationId: the namespace isn't it
        found, base = _blocks_value(code, "namespace")
        if not found:
            base = _package(module.manifests)
    version = next((d.value("versionName") for d in code.blocks("defaultConfig") if d.value("versionName")[0]),
                   (False, None))[1]
    suffix = _debug_suffix(code, not module.applies)
    out = []
    for combo in _combos(code):
        app_id = next((f.app_id[1] for f in combo if f.app_id[0]), base)
        for f in combo:
            if f.suffix[0]:
                app_id = None if app_id is None or f.suffix[1] is None else app_id + f.suffix[1]
        names = [f.name for f in combo]
        flavor = _joined(names)
        name = flavor + "Debug" if names else "debug"
        # its source sets, as Gradle ranks them (lowest first): main, each flavor (the first dimension's last), the
        # flavors' combination, the build type, the variant
        ranked = ["main", *reversed(names), *([flavor] if len(names) > 1 else []), "debug", name]
        manifests = [text for s in ranked for text, at in zip(module.manifests, module.sets) if at == s]
        out.append(Variant(module.path, name, app_id, suffix,
                           next((f.version[1] for f in combo if f.version[0]), version),
                           offer=PICK if _phone(manifests) else GREY))
    return out


def _blocks_value(code: _Code, key: str) -> tuple[bool, str | None]:
    """`key` set at the top of the script or inside its android block (namespace in `android { … }`)."""
    for body in [code, *code.blocks("android")]:
        if (v := body.value(key))[0]:
            return v
    return False, None



def _strings(folder: Path) -> dict[str, str]:
    """The module's own string values: every res/values/*.xml of its main source set (an old layout's res/ too)."""
    out: dict[str, str] = {}
    for values in (folder / "src/main/res/values", folder / "res/values"):
        try:
            paths = sorted(values.glob("*.xml"))
        except OSError:
            continue
        for path in paths:
            try:
                tree = ET.fromstring(_read(path))
            except ET.ParseError:
                continue
            for s in tree.iter("string"):
                if (name := s.get("name")) and name not in out:
                    out[name] = "".join(s.itertext()).strip().strip('"').replace("\\'", "'").replace('\\"', '"')
    return out


def _res_value(code: _Code, key: str) -> str | None:
    """A `resValue("string", key, "…")` literal in defaultConfig (some apps name themselves there)."""
    for body in code.blocks("defaultConfig"):
        for m in body.find(rf"""(?<![\w.])resValue\s*\(?\s*["']string["']\s*,\s*["']{re.escape(key)}["']\s*,\s*"""):
            if (lit := _LITERAL.match(body.text, m.end())) and lit[2]:
                return lit[2]
    return None


ANDROID = "{http://schemas.android.com/apk/res/android}"


def _label(module: _Module, all_modules: list[tuple[str, Path]]) -> str | None:
    """The launcher activity's label, else the application's: a literal, or a @string looked up in the module, its
    defaultConfig's resValue, then every module."""
    activities, apps = [], []
    for text in module.manifests:
        try:
            app = ET.fromstring(text).find("application")
        except ET.ParseError:
            continue
        if app is None:
            continue
        for act in [*app.iter("activity"), *app.iter("activity-alias")]:
            if any(_launcher(ET.tostring(f, encoding="unicode")) for f in act.findall("intent-filter")):
                activities.append(act.get(ANDROID + "label"))
        apps.append(app.get(ANDROID + "label"))
    for raw in filter(None, activities + apps):
        for _ in range(5):  # a string may name another (@string/app_name_prod)
            if not raw.startswith("@string/"):
                break
            key = raw.removeprefix("@string/")
            raw = _strings(module.folder).get(key) or _res_value(module.code, key) or next(
                (v for _, f in all_modules if f != module.folder and (v := _strings(f).get(key))), "@")
        if raw and not raw.startswith("@") and "${" not in raw:
            return raw
    return None



def read(root: Path) -> Project:
    """The project at `root`: its app modules' debug variants (the launcher module's first; a watch, TV or car app's
    GREY) and the label, a phone app's."""
    modules = _app_modules(root)
    variants = tuple(v for m in modules for v in _variants(m))
    phone = next((m for m in modules if any(v.module == m.path and v.offer == PICK for v in variants)),
                 modules[0] if modules else None)
    label = _label(phone, _modules(root)) if phone else None
    return Project(root, variants, label)


def _single(folder: Path, top: Path) -> bool:
    """A one-project build whose own script is an app, with no settings file in it or in a folder above it up to
    `top`: a module of a project whose settings this text can't read is never taken alone."""
    above = [folder, *(d for d in folder.parents if d.is_relative_to(top))]
    return all(_first(d, SETTINGS) is None for d in above) and _first(folder, SCRIPTS) is not None \
        and bool(_app_modules(folder))


def _project(folder: Path) -> bool:
    return _first(folder, SETTINGS) is not None and bool(_app_modules(folder))


def find_root(path: Path, *, upward: bool = True) -> Path:
    """The project root for `path`: the nearest folder at or above it with a settings file and an app module (a
    build-logic/ with its own settings file is passed over upward); else the nearest one-project app build above;
    else exactly one project one level below. `upward=False` (an unpacked zip) never looks above `path`. Refused
    with migrate.no_project, migrate.no_app_module or migrate.several_projects."""
    path = Path(os.path.abspath(path))
    up, top = ([path, *path.parents], Path(path.anchor)) if upward else ([path], path)
    if (root := next((d for d in up if _project(d)), None) or next((d for d in up if _single(d, top)), None)):
        return root
    try:
        below = sorted(d for d in path.iterdir() if d.is_dir() and not is_link(d) and not d.name.startswith("."))
    except OSError:
        below = []
    found = [d for d in below if _project(d) or _single(d, top)]
    if len(found) == 1:
        return found[0]
    if found:
        raise config.ConfigError.keyed("migrate.several_projects", path=path, names=", ".join(d.name for d in found))
    if (settings := next((d for d in up if _first(d, SETTINGS)), None)) is not None:
        raise config.ConfigError.keyed("migrate.no_app_module", path=settings)
    raise config.ConfigError.keyed("migrate.no_project", path=path)



# on top of the copy's skip(): what Gradle, Android Studio and the NDK write while the project is built or opened,
# and what the OS or an editor leaves beside files. The copy keeps them; they are never a change to the project
SKIP_FINGERPRINT = {"local.properties", ".kotlin", ".cxx", ".externalNativeBuild", ".DS_Store", "Thumbs.db",
                    "desktop.ini", "xcuserdata"}  # the last: what Xcode rewrites on every open
SIGNED_OUTPUT = {"output-metadata.json", "baselineProfiles"}  # Studio's in <module>/release or /debug


def _fingerprint_skip(folder: str, root: Path, names: list[str]) -> set[str]:
    here = Path(folder)
    out = skip(folder, names) | {n for n in names if n in SKIP_FINGERPRINT
                                 or n.endswith((".iml", ".swp", "~", ".xcuserstate"))}  # the last: Xcode's
    if here == root:
        out |= {"captures"} & set(names)  # Android Studio's, at the project root only
    if here.name in ("release", "debug") and any((here.parent / s).exists() for s in SCRIPTS):
        out |= SIGNED_OUTPUT & set(names)
    return out
BLOCK = 1 << 20


def _file_hash(path: str) -> str | None:
    """The SHA-256 of a regular file's content, read in 1 MB blocks; None for what the copy doesn't copy either (a
    FIFO, a socket, a device). Opened without following a link and non-blocking: a file swapped for a FIFO can't hang
    it. An unreadable file hashes as "unreadable": it reads as a change, and a new migration's copy names it."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))  # BINARY: Windows reads the bytes
    except OSError:
        return hashlib.sha256(b"unreadable").hexdigest()
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        h = hashlib.sha256()
        while block := os.read(fd, BLOCK):
            h.update(block)
        return h.hexdigest()
    except OSError:
        return hashlib.sha256(b"unreadable").hexdigest()
    finally:
        os.close(fd)


def fingerprint(root: Path, migrations: Path | None = None) -> tuple[str, dict[str, str]]:
    """(the project's fingerprint, the SHA-256 of each file by its path relative to `root`, with /) over what the copy
    copies, minus the `migrations` folder when it is inside the project (known by identity, not path). A link counts
    as its target's text and is never followed. On Windows a name in another case is the same file; on macOS a rename
    that only changes the case is a change (aapt2 refuses capitals)."""
    hashes: dict[str, str] = {}
    own = None
    if migrations is not None:
        with contextlib.suppress(OSError):  # not made yet: nothing of harmonify's in the project
            own = os.stat(migrations)
    for folder, dirs, names in os.walk(root):  # never into a linked folder: it is listed, not entered
        dropped = _fingerprint_skip(folder, root, dirs + names)
        here = Path(folder).relative_to(root)
        for n in dirs if own is not None else ():
            with contextlib.suppress(OSError):  # gone since it was listed
                if os.path.samestat(os.lstat(os.path.join(folder, n)), own):
                    dropped.add(n)
        entered = []
        for n in dirs + names:
            if n in dropped:
                continue
            path = os.path.join(folder, n)
            if os.path.isjunction(path):  # Windows: its target can't be judged; never hashed or entered
                continue
            if os.path.islink(path):
                with contextlib.suppress(OSError):
                    hashes[(here / n).as_posix()] = hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
            elif n in dirs:
                entered.append(n)
            elif (h := _file_hash(path)) is not None:
                hashes[(here / n).as_posix()] = h
        dirs[:] = entered
    key = (lambda k: unicodedata.normalize("NFC", k)) if sys.platform == "darwin" else os.path.normcase
    lines = sorted(os.fsencode(key(k)) + b"\0" + v.encode() for k, v in hashes.items())
    return hashlib.sha256(b"\n".join(lines)).hexdigest(), hashes



def _flutter(folder: Path) -> bool:
    text = _read(folder / "pubspec.yaml")
    return bool(re.search(r"^\s*flutter\s*:\s*\n\s+sdk\s*:\s*flutter", text, re.M))


def _react_native(folder: Path) -> bool:
    try:
        deps = json.loads(_read(folder / "package.json") or "{}").get("dependencies", {})
    except (ValueError, AttributeError):
        return False
    return isinstance(deps, dict) and "react-native" in deps


def framework(root: Path) -> str | None:
    """"flutter" or "react_native" when the app at `root` (its native folder, or the folder around it) is one: its
    screens are Dart or JavaScript, the native folder only their shell."""
    if any(map(_flutter, (root, root.parent))):
        return "flutter"
    return "react_native" if any(map(_react_native, (root, root.parent))) else None


def refused(root: Path) -> tuple[str, str] | None:
    """(message key, module) when harmonify doesn't migrate this kind of app: Flutter, React Native, Compose
    Multiplatform screens. A shared Kotlin Multiplatform module beside native screens is accepted."""
    settings = _read(s) if (s := _first(root, SETTINGS)) else ""
    kind = framework(root)
    if kind == "flutter" or re.search(r"dev\.flutter\.flutter-plugin-loader|flutter_tools/gradle", settings):
        return "migrate.flutter", ""
    if kind == "react_native" or re.search(r"@react-native|native_modules\.gradle", settings):
        return "migrate.react_native", ""
    catalogs, apps = _catalogs(root), _app_modules(root)
    for path, folder in _modules(root):
        script = _first(folder, SCRIPTS)
        if script and "org.jetbrains.compose" in _plugins(_Code(_read(script)), catalogs) \
                and (folder / "src/commonMain").is_dir():
            # the app module itself, or a shared module whose screens the app module only shows (a launcher's few
            # files and no layouts); a shared module beside the app's own native screens is accepted
            if path in (m.path for m in apps) or not (apps and _native_screens(apps[0].folder)):
                return "migrate.compose_mp", path
    return None


def _native_screens(folder: Path) -> bool:
    """The app module has screens of its own: layouts, or more source files than a launcher activity needs."""
    main = folder / "src/main"
    if any((main / "res/layout").glob("*.xml")):
        return True
    # shortcut: a source-file count, not a reading of which module draws the screens; the original's build can tell
    return sum(1 for p in _walk(main, 50) if p.suffix in (".kt", ".java")) > 5



def apk_variants(variants: tuple[Variant, ...] | list[Variant], package: str) -> list[Variant]:
    """The variants an APK with app ID `package` can be: exact matches first (a release APK of a debug-suffixed
    project matches its app_id); only when none matches exactly, those without a debug suffix read as a non-empty
    literal (one set where this text can't see it: an `if`, another file, a convention plugin) whose app_id the
    package extends. A variant whose app_id isn't known matches any package. [] = another app: only ever said on what
    was read, never on what wasn't found."""
    unknown = [v for v in variants if v.app_id is None]
    exact = [v for v in variants if v.app_id is not None and package in {v.app_id, v.app_id + (v.debug_suffix or "")}]
    return (exact or [v for v in variants if v.app_id is not None and not v.debug_suffix
                      and package.startswith(v.app_id + ".")]) + unknown



class UnsafeZip(Exception):
    """A member would land outside the folder (an absolute path or `..`)."""


def _parts(name: str) -> list[str]:
    return [p for p in re.split(r"[/\\]", name) if p not in ("", ".")]


def zip_members(z: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The members to write, after refusing the whole zip for one unsafe name; what the source copy would skip (skip())
    is left out, so the unpacked tree already is the copy."""
    infos = z.infolist()
    for i in infos:
        n = i.filename
        if n.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", n) or ".." in _parts(n):
            raise UnsafeZip(n)
    files = {"/".join(_parts(i.filename)) for i in infos}
    dirs = {"/".join(p[:k]) for f in files for p in [f.split("/")] for k in range(len(p))}
    bundles_in = {d.rpartition("/")[0] for d in dirs if d.endswith(XCODE_BUNDLES)}  # folders holding an Xcode bundle

    def skipped(parts: list[str]) -> bool:
        for k, part in enumerate(parts):
            here = "/".join(parts[:k])
            pre = f"{here}/" if here else ""
            if part in SKIP or (k == len(parts) - 1 and part.endswith(".apk")):
                return True
            if k < len(parts) - 1 and (part == ".build" and f"{pre}Package.swift" in files
                                       or part == "DerivedData" and here in bundles_in):
                return True  # as skip(): SwiftPM's and Xcode's build output
            if part == "build" and k < len(parts) - 1:
                if any(f"{pre}{s}" in files for s in SCRIPTS) or any(f"{pre}build/{d}" in dirs for d in GRADLE_OUT):
                    return True
        return False

    return [i for i in infos if not skipped(_parts(i.filename))]


# reserved device names, with or without an extension (COM¹ too); characters Windows refuses; a dot or space at the end
WIN_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(\..*)?", re.IGNORECASE | re.DOTALL)
WIN_REFUSED = re.compile(r'[<>:"|?*\x00-\x1f]|[. ]$')


def _upper(name: str) -> str:
    """`name` as NTFS compares it: each character upper-cased alone (never ß to SS)."""
    return "".join(u if len(u := c.upper()) == 1 else c for c in name)


def needs_name_check() -> bool:
    """Windows (NTFS) and macOS (APFS) keep names that differ only in case as one; Windows refuses some names too."""
    return os.name == "nt" or sys.platform == "darwin"


def windows_names(paths: Iterable[str]) -> None:
    """Refuses a project this computer can't hold exactly, before anything of it is copied or unpacked: on Windows a
    name it can't store (migrate.win_name); on Windows and macOS two names that differ only in case (macOS: or in
    Unicode normalisation), which it keeps as one (migrate.case_clash). `paths`: relative, with / or \\ (a zip's
    member names); their folders are checked too. Never renamed silently. shortcut: a case-sensitive APFS volume is
    treated as case-insensitive (rare, and the safe side)."""
    mac = sys.platform == "darwin"
    seen: dict[str, str] = {}
    for path in paths:
        parts = _parts(path)
        for k, part in enumerate(parts, 1):
            here = "/".join(parts[:k])
            if not mac and (WIN_RESERVED.fullmatch(part) or WIN_REFUSED.search(part)):
                raise config.ConfigError.keyed("migrate.win_name", name=terminal.printable(here))
            if (first := seen.setdefault(host.apfs_key(here) if mac else _upper(here), here)) != here:
                raise config.ConfigError.keyed("migrate.case_clash.macos" if mac else "migrate.case_clash",
                                               first=terminal.printable(first), second=terminal.printable(here))


def zip_size(infos: list[zipfile.ZipInfo]) -> int:
    """The declared unpacked size: zipfile never reads more than a member declares."""
    return sum(i.file_size for i in infos)

