"""The source app's size for the report: lines per language, resources, and what isn't counted. Never follows a link
and never fails on what it reads. The headline is the app's code in SEI physical source lines (CMU/SEI-92-TR-20), with
the library source it builds from and without tests or build scripts; `SourceSize.everything` counts every line the AI
can read as ghloc.dev does, so a customer can check it there."""

from __future__ import annotations

import os
import re
import stat
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from harmonify.agent.hmfy.strings import (BASE, CARRIER, MAX_XCSTRINGS, Lang, android_folder, dev_region,
                                          ios_folder)
from harmonify.android.project import skip
from harmonify.android.withhold import LISTING
from harmonify.report import catalog
from harmonify.system.files import is_link

SOURCE_SKIP_DIRS = {".git", "__MACOSX", ".gradle", ".idea", ".cxx", "node_modules", "Pods"}
# Vendored dependencies and build output don't contribute to the app's language and resource tables.
SKIP_DIRS = SOURCE_SKIP_DIRS | {"build", "Carthage"}
BUILD_DIRS = {"buildSrc", "build-logic"}
BUILD_NAMES = {"gradle.properties", "CMakeLists.txt", "Package.swift"}
BUILD_SUFFIXES = (".gradle", ".gradle.kts", ".toml", ".mk")
SETTINGS = {"settings.gradle", "settings.gradle.kts"}
TEST_DIRS = {"test", "tests", "androidTest", "testDebug", "testRelease", "unitTest", "commonTest", "jvmTest",
             "iosTest", "androidUnitTest", "testFixtures", "sharedTest", "testing", "screenshotTests", "benchmark",
             "benchmarks", "baselineprofile"}
LANGUAGES = {".kt": "Kotlin", ".java": "Java", **dict.fromkeys(
    (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl"), "C / C++"),
    ".swift": "Swift", ".m": "Objective-C", ".mm": "Objective-C"}
CODED = {*LANGUAGES, ".gradle", ".kts"}  # tests' and build scripts' code; a JSON fixture or .properties is data
XML_LANGUAGE = "Layout and resource XML"
ORDER = ("Kotlin", "Java", "C / C++", "Swift", "Objective-C", XML_LANGUAGE)
BINARY_NAMED = (".so", ".jar", ".aar")
HEAD = 8192
MAX_VALUES_XML = 5 << 20  # a real values file is a few hundred KB; bigger isn't parsed (counted as unparsed)
# Resource rows, in display order; folder kinds are the part of a res/ folder's name before its first dash.
RESOURCE_ROWS = ("Strings", "Plurals", "String arrays", "Translations besides the default", "Layouts", "Menus",
                 "Navigation graphs", "Images", "Drawable XML files", "Fonts", "Animations", "Raw files", "Assets",
                 "Colours", "Dimensions")
FOLDER_ROWS = {"layout": "Layouts", "menu": "Menus", "navigation": "Navigation graphs", "font": "Fonts",
               "anim": "Animations", "animator": "Animations", "raw": "Raw files"}
VALUE_ROWS = {"string": "Strings", "plurals": "Plurals", "string-array": "String arrays", "color": "Colours",
              "dimen": "Dimensions"}
# Compose Multiplatform keeps the same values/, values-de/, drawable/ layout under composeResources/
RES_DIRS = {"res", "composeResources"}
SURROGATE = re.compile("[\ud800-\udfff]")  # an undecodable file name byte, as os.walk hands it over
CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # ghloc.dev takes a file holding any of these for binary
# possessive: a literal that doesn't close fails in one pass, with no backtracking
DOUBLE = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"')
SINGLE = re.compile(r"'[^'\\]*+(?:\\.[^'\\]*+)*+'")
# (code-state tokens, in-comment tokens). Kotlin and Swift block comments nest; Java, Groovy and C ones don't.
# Kotlin, Swift, Java (text blocks) and Groovy have multi-line triple-quoted strings; Groovy also '''.
_C = (re.compile(r'//|/\*|"|\''), re.compile(r"\*/"))
_C_TRIPLE = (re.compile(r'//|/\*|"""|"|\''), re.compile(r"\*/"))
_GROOVY = (re.compile(r"""//|/\*|'''|"{3}|"|'"""), re.compile(r"\*/"))
_NESTING = (_C_TRIPLE[0], re.compile(r"/\*|\*/"))
STYLES = {**dict.fromkeys((".kt", ".kts", ".swift"), _NESTING), ".java": _C_TRIPLE, ".gradle": _GROOVY,
          **dict.fromkeys((".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".m", ".mm"), _C),
          ".xml": (re.compile(r'<!--|"|\''), re.compile("-->"))}


@dataclass
class Lines:
    files: int = 0
    code: int = 0
    comment: int = 0
    blank: int = 0
    total: int = 0
    nonblank: int = 0  # as ghloc.dev counts: lines with more than spaces, tabs and CRs; a binary file is one

    def add(self, other: Lines) -> None:
        for name in ("files", "code", "comment", "blank", "total", "nonblank"):
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass
class SourceSize:
    languages: dict[str, Lines] = field(default_factory=dict)
    total: Lines = field(default_factory=Lines)  # the languages and the libraries: the headline is its code
    resources: dict[str, int] = field(default_factory=dict)
    unparsed_values: int = 0
    libraries: dict[str, Lines] = field(default_factory=dict)  # per library in _library/: all its files
    tests: Lines = field(default_factory=Lines)
    build_scripts: Lines = field(default_factory=Lines)
    docs: Lines = field(default_factory=Lines)
    other: dict[str, Lines] = field(default_factory=dict)  # by extension
    translations: Lines = field(default_factory=Lines)  # the app's own
    store: Lines = field(default_factory=Lines)  # fastlane/metadata: the store listing's texts
    unparsed_catalogs: int = 0
    unreadable_catalogs: int = 0
    binary_files: int = 0
    links: int = 0
    binary_named: list[str] = field(default_factory=list)
    platform: str = "Android"  # the source app's: "iOS" when it has an Xcode project or a Swift package and no
    # AndroidManifest.xml

    @property
    def everything(self) -> Lines:
        """Every file the AI can read and its lines, as ghloc.dev counts them (only `files` and `nonblank`)."""
        parts = (self.total, self.tests, self.build_scripts, self.docs, *self.other.values(), self.translations,
                 self.store)
        one_line = self.binary_files + self.links
        return Lines(files=one_line + sum(ln.files for ln in parts), nonblank=one_line + sum(ln.nonblank for ln in parts))


def count_lines(text: str, ext: str) -> Lines:
    """One file's lines, scanned left to right: a comment marker inside a single-line `"..."`/`'...'` literal or a
    multi-line triple-quoted string is text, and a quote inside a comment is comment text. A literal that doesn't
    close on its line runs to the line's end. Each line is scanned once: linear in its length, whatever it holds."""
    style = STYLES.get(ext)
    out = Lines(files=1)
    depth, triple = 0, ""
    rows = text.split("\n")
    if rows and rows[-1] == "":
        rows.pop()
    for row in rows:
        out.total += 1
        if not row.strip():
            out.blank += 1
            continue
        if style is None:
            out.code += 1
            continue
        token, block = style
        i, n, code, comment = 0, len(row), False, False
        while i < n:
            if triple:
                code = True
                j = row.find(triple, i)
                if j < 0:
                    break
                i, triple = j + 3, ""
            elif depth:
                comment = True
                m = block.search(row, i)
                if not m:
                    break
                depth += 1 if m.group() == "/*" else -1  # only a nesting language's block pattern finds "/*"
                i = m.end()
            else:
                m = token.search(row, i)
                stop = m.start() if m else n
                code = code or bool(row[i:stop].strip())
                if not m:
                    break
                t = m.group()
                if t == "//":
                    comment = True
                    break
                if t in ("/*", "<!--"):
                    depth, comment, i = 1, True, m.end()
                elif t in ('"""', "'''"):
                    triple, code, i = t, True, m.end()
                else:  # a quote: skip its literal; one that doesn't close holds the rest of the line
                    code = True
                    lit = (DOUBLE if t == '"' else SINGLE).match(row, stop)
                    if not lit:
                        break
                    i = lit.end()
        if code or not comment:
            out.code += 1
        else:
            out.comment += 1
    return out


def _count(data: bytes, ext: str) -> Lines:
    """A file's lines: by `count_lines`, and non-blank as ghloc.dev counts them (from the bytes, as it does)."""
    out = count_lines(data.decode("utf-8", "replace"), ext)
    out.nonblank = 1 if CONTROL.search(data) else sum(1 for row in data.split(b"\n") if row.strip(b" \t\r"))
    return out


def _stream_nonblank(file: BinaryIO) -> tuple[int, bool]:
    """Count lines and detect binary files with bounded reads, even for one long line."""
    count = 0
    partial = False
    while data := file.read(64 << 10):
        if CONTROL.search(data):
            return 1, True
        rows = data.split(b"\n")
        partial |= bool(rows[0].strip(b" \t\r"))
        if len(rows) > 1:
            count += partial + sum(bool(row.strip(b" \t\r")) for row in rows[1:-1])
            partial = bool(rows[-1].strip(b" \t\r"))
    return count + partial, False


def _binary() -> Lines:
    return Lines(files=1, nonblank=1)


def _coded(lines: Lines, ext: str, library: bool = False) -> Lines:
    """Lines outside the app's code (a test, a build script, data): code only in a language's file, and none in a
    library's, whose code (in the headline) is only that of its source files and resource XML."""
    if library or ext not in CODED:
        lines.code = 0
    return lines


def _open(path: str) -> BinaryIO:
    return os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)), "rb")


def _read_catalog(path: str, out: SourceSize) -> Lines | None:
    try:
        with _open(path) as f:
            size = os.fstat(f.fileno()).st_size
            data = f.read(size + 1) if size <= MAX_XCSTRINGS else None
            if data is None or len(data) > MAX_XCSTRINGS:
                f.seek(0)
                nonblank, _ = _stream_nonblank(f)
                lines, kept = Lines(files=1, nonblank=nonblank), None
            else:
                lines = _count(data, ".xcstrings")
                kept = catalog.source_lines(data) if not CONTROL.search(data) else None
    except OSError:
        out.unreadable_catalogs += 1
        return None
    if kept is None:
        out.unparsed_catalogs += 1
    else:
        out.translations.nonblank += lines.nonblank - kept
        lines.nonblank = kept
    return lines


def _read(path: str, whole: bool) -> bytes | None:
    """The file's bytes (only the first 8 KB unless `whole` or the head has no NUL); None on a read error."""
    try:
        with _open(path) as f:
            head = f.read(HEAD)
            # shortcut: a text file is read whole; a multi-GB text file in a source tree would cost its size in memory
            return head + f.read() if whole or b"\0" not in head else head
    except OSError:
        return None


def _values(data: bytes, rows: dict[str, int]) -> bool:
    """Counts a default-language values file's entries; False when it doesn't parse."""
    if len(data) > MAX_VALUES_XML:
        return False
    try:
        root = ET.fromstring(data)  # expat: no external entities fetched, entity expansion bounded
    except Exception:  # untrusted input: any parser failure means "skipped and counted in a note"
        return False
    for child in root:
        row = VALUE_ROWS.get(child.tag) if isinstance(child.tag, str) else None
        if row:
            rows[row] = rows.get(row, 0) + 1
    return True


def measure(source: Path) -> SourceSize:
    """Sizes `source/`: each file goes to the first part that matches it."""
    out = SourceSize()
    languages: dict[str, Lines] = {}
    rows: dict[str, int] = {}
    named: set[str] = set()
    codes: set[str] = set()
    distinct: dict[str, set[tuple[str, str]]] = {}
    gradle_dirs: set[str] = set()  # inside a Gradle build (a folder with settings.gradle(.kts) or below one)
    build_dirs: set[str] = set()
    test_dirs: set[str] = set()
    android = ios = False
    dev = None  # the iOS development language, read at the first .lproj folder
    root = os.fspath(source)
    if is_link(root):
        return out

    def excluded(parts: tuple[str, ...]) -> tuple[Lines | None, Lang | None]:
        nonlocal dev
        if any(a == "fastlane" and b == "metadata" for a, b in zip(parts, parts[1:])):
            return out.store, None
        for parent, name in zip(("", *parts), parts):
            if parent in RES_DIRS and name.startswith("values-"):
                # A carrier's values-mcc310-de can still contain translations.
                qual = next((q for q in name.split("-")[1:] if not CARRIER.fullmatch(q)), None)
                lang = android_folder(f"values-{qual}") if qual else None
            elif name.endswith(".lproj") and name != "mul.lproj":
                dev = dev or dev_region(root, SKIP_DIRS | TEST_DIRS | {"DerivedData", "_library"})
                lang = ios_folder(name.removesuffix(".lproj"), dev)
            else:
                continue
            if isinstance(lang, Lang) and lang != BASE:
                return out.translations, lang
        return None, None

    def library_part(parts: tuple[str, ...]) -> Lines | None:
        """The library a file in the folder `parts` belongs to, if any: its tests, data and translations too."""
        if parts[:1] != ("_library",):
            return None
        return out.libraries.setdefault(parts[1] if len(parts) > 1 else "_library", Lines())

    def add_link(parts: tuple[str, ...], name: str, folder: bool = False) -> None:
        # a linked folder _library/Ext is library Ext's; a link named _library at the top is only a link
        bucket = library_part((*parts, name) if folder and parts else parts) or excluded((*parts, name))[0]
        if bucket is None:
            out.links += 1
        else:
            bucket.add(_binary())

    for top, dirs, files in os.walk(root):  # followlinks=False: a linked folder is listed, never entered
        rel = os.path.relpath(top, root)
        parts = () if rel == "." else tuple(rel.split(os.sep))
        name = parts[-1] if parts else ""
        dropped = (skip(top, dirs, ignore_probe_errors=True)
                   if {"build", ".build", "DerivedData"}.intersection(dirs) else set())
        if name == "Carthage":
            dropped.update(("Build", "Checkouts"))
        dirs[:] = sorted(d for d in dirs if d not in SOURCE_SKIP_DIRS and d not in dropped)
        linked = {d for d in dirs if is_link(os.path.join(top, d))}  # os.walk can enter a junction
        for folder in linked:
            add_link(parts, folder, folder=True)
        dirs[:] = [d for d in dirs if d not in linked]
        detailed = not any(p.startswith(".") or p in SKIP_DIRS for p in parts)
        if detailed:
            android = android or "AndroidManifest.xml" in files
            ios = ios or "Package.swift" in files or any(d.endswith((".xcodeproj", ".xcworkspace")) for d in dirs)
        parent = os.path.dirname(top)
        settings = bool(SETTINGS & set(files))
        # a build inside the build (an included build such as convention plugins); a source whose project sits
        # one folder down, with nothing at the root, keeps its code
        if parent in build_dirs or name in BUILD_DIRS or (settings and parent in gradle_dirs):
            build_dirs.add(top)
        # _library/ starts no build: a library's first settings.gradle, at any depth, is its own build's root (its
        # source), never an included build of the app's
        if (settings or parent in gradle_dirs) and parts != ("_library",):
            gradle_dirs.add(top)
        if parent in test_dirs or name in TEST_DIRS or name.endswith(("-testing", "Tests")):  # Tests: Xcode targets
            test_dirs.add(top)
        in_res = bool(RES_DIRS.intersection(parts))
        values_kid = any(p.startswith("values-") for p in parts)
        own = library_part(parts)  # a library's file is its part, of any kind, and never one of the app's resources
        res_kind = name.split("-")[0] if own is None and len(parts) >= 2 and parts[-2] in RES_DIRS else None
        in_assets = own is None and "assets" in parts
        exclusion, lang = excluded(parts)
        for file in sorted(files):
            if file.startswith("._") or file in {".git", ".DS_Store"} or (not parts and file == LISTING):
                continue
            path = os.path.join(top, file)
            try:
                mode = os.lstat(path).st_mode
            except OSError:
                continue
            if stat.S_ISLNK(mode):
                add_link(parts, file)
            if not stat.S_ISREG(mode):
                continue  # a link, a pipe or a device: never followed or opened
            ext = SURROGATE.sub("\ufffd", os.path.splitext(file)[1].lower())
            if exclusion is not None:
                data = _read(path, False)
                if data is not None:
                    (own or exclusion).add(_binary() if b"\0" in data else _coded(_count(data, ext), ext, bool(own)))
                    if (detailed and lang is not None and res_kind == "values" and ext == ".xml"
                            and top not in test_dirs and top not in build_dirs and b"<string" in data):
                        codes.add(lang.language)
                continue
            if detailed and (top in build_dirs or file in BUILD_NAMES or file.endswith(BUILD_SUFFIXES)
                             or file.startswith("Package@swift-")):  # a Swift package's manifest for one tools version
                bucket = own or out.build_scripts
            elif detailed and top in test_dirs:
                bucket = own or out.tests
            else:
                bucket = None
            if ext == ".xcstrings" and own is None:  # a library's catalog: all its lines are the library's
                lines = _read_catalog(path, out)
                if lines is not None:
                    if bucket is None:
                        bucket = out.other.setdefault(ext, Lines())
                    bucket.add(_coded(lines, ext))
                continue
            if not detailed:
                try:
                    with _open(path) as f:
                        nonblank, binary = _stream_nonblank(f)
                except OSError:
                    continue
                if own is not None:
                    own.add(Lines(files=1, nonblank=nonblank))
                elif binary:
                    out.binary_files += 1
                else:
                    out.other.setdefault(ext or "(none)", Lines()).add(Lines(files=1, nonblank=nonblank))
                continue
            if bucket is not None:
                data = _read(path, False)
                if data is not None:  # a test image or a bundled jar: one line, as ghloc.dev counts it
                    bucket.add(_binary() if b"\0" in data else _coded(_count(data, ext), ext, bool(own)))
                continue
            # past the tests: resources count here, whatever bucket the file then lands in
            if in_assets:
                rows["Assets"] = rows.get("Assets", 0) + 1
            if res_kind in ("drawable", "mipmap"):
                row = "Drawable XML files" if ext == ".xml" else "Images"
                distinct.setdefault(row, set()).add((parent, file.split(".")[0]))
            elif res_kind in FOLDER_ROWS:
                distinct.setdefault(FOLDER_ROWS[res_kind], set()).add((parent, file.split(".")[0]))
            if ext in LANGUAGES or (ext == ".xml" and in_res and not values_kid):
                data = _read(path, True)
                if data is None:
                    continue
                if b"\0" in data:
                    if own is not None:
                        own.add(_binary())
                    else:
                        out.binary_files += 1
                    continue
                (own or languages.setdefault(LANGUAGES.get(ext, XML_LANGUAGE), Lines())).add(_count(data, ext))
                if name == "values" and res_kind and not _values(data, rows):
                    out.unparsed_values += 1
                continue
            if ext == ".md":
                data = _read(path, True)
                if data is not None:
                    (own or out.docs).add(_binary() if b"\0" in data else _coded(_count(data, ext), ext))
                continue
            data = _read(path, False)
            if data is None:
                continue
            if b"\0" in data:  # the whole file: a PDF has none in its first 8 KB but is no text file
                if own is not None:
                    own.add(_binary())
                else:
                    out.binary_files += 1
                if ext in BINARY_NAMED and file != "gradle-wrapper.jar":  # Gradle's tool, not a library
                    named.add(SURROGATE.sub("\ufffd", file))
            else:  # a night or vNN values file too: not a translation
                (own or out.other.setdefault(ext or "(none)", Lines())).add(_coded(_count(data, ext), ext, bool(own)))
    out.libraries = {k: v for k, v in out.libraries.items() if v.files}  # none whose files all failed to read
    for row, keys in distinct.items():
        rows[row] = len(keys)
    if codes:
        rows["Translations besides the default"] = len(codes)
    out.resources = {r: rows[r] for r in RESOURCE_ROWS if rows.get(r)}
    out.languages = {k: languages[k] for k in ORDER if k in languages}
    for lines in (*out.languages.values(), *out.libraries.values()):
        out.total.add(lines)
    out.binary_named = sorted(named)
    out.platform = "iOS" if ios and not android else "Android"
    return out
