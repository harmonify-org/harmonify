"""The one unpacker, for Temurin, Google's SDK zips and Huawei's zips: file modes and links are kept, from tar and
from zip (an unpack that drops links breaks npm), and an archive with any member that would land or point outside the
destination is refused whole."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tarfile
import unicodedata
import zipfile
from collections.abc import Callable
from pathlib import Path

from harmonify import config
from harmonify.system import files

HOPS = 40  # links followed through other links before a chain counts as a loop


class Unsafe(Exception):
    """A member would land or point outside the destination (or, on Windows, is a link)."""


def _filter_fixed() -> bool:
    """tarfile's data filter got its escape fixes (CVE-2025-4517 and its siblings) in 3.12.11 and 3.13.4."""
    v = tuple(sys.version_info[:3])
    return v >= (3, 13, 4) or (3, 12, 11) <= v < (3, 13)


def untar(archive: Path, dest: Path) -> None:
    """Unpacks a .tar.gz into `dest` with tarfile's data filter: modes and links inside the archive kept; absolute
    paths, `..`, links leaving `dest`, devices and set-uid bits refused or cleared. Every member is checked before the
    first is written; the filter checks each again as it writes."""
    if not _filter_fixed():
        raise config.ConfigError.keyed("toolchain.python_too_old")
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        try:
            for m in members:
                tarfile.data_filter(m, str(dest))
            tar.extractall(dest, members=members, filter="data")
        except tarfile.FilterError as e:
            raise Unsafe(str(e)) from None


def _absolute(name: str) -> bool:
    return name.startswith(("/", "\\")) or bool(re.match(r"[A-Za-z]:", name))


def _ntfs_key(name: str) -> str:
    """A name as Windows (NTFS) compares it: each character below U+10000 upper-cased on its own to one below it,
    nothing more (its upcase table has one entry per UTF-16 unit: ß and SS, é and e + U+0301, and two cases of a
    character above U+FFFF stay two names)."""
    return "".join(u if ord(c) < 0x10000 and len(u := c.upper()) == 1 and ord(u) < 0x10000 else c for c in name)


def _apfs_key(name: str) -> str:
    """A name as macOS (APFS) compares it (host.apfs_key, the one macOS rule)."""
    from harmonify.system import host

    return host.apfs_key(name)


def _any_key(name: str) -> str:
    """The most a file system could fold: the links check runs with it on every OS, beside this OS's own fold."""
    return unicodedata.normalize("NFC", name).casefold()


# a name as this OS's case-insensitive file system compares it, for dropping the second of a pair (as an unzipper there
# does): a key that folds more than the OS would drop a file the OS keeps apart. Linux: the links check only
_key = {"win32": _ntfs_key, "darwin": _apfs_key}.get(sys.platform, _any_key)


def _same(name: str) -> str:
    return name


def _inside(link: str, links: dict[str, str], key: Callable[[str], str]) -> bool:
    """Whether the link member `link` resolves inside the destination, following other link members on the way as
    the file system would (`e -> .` then `l -> e/..` leaves it). `links` is keyed by `key`: `_same` walks as a
    case-sensitive file system does, `_key` as a case-insensitive one (`l -> E/..` where E and e are one folder);
    _plan refuses a link that leaves on either."""
    path, todo, hops = key(link).split("/")[:-1], links[key(link)].split("/"), 0
    while todo:
        part = todo.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not path:
                return False
            path.pop()
            continue
        path.append(key(part))
        if (here := "/".join(path)) in links:
            hops += 1
            if hops > HOPS or _absolute(links[here]):
                return False
            path.pop()
            todo = links[here].split("/") + todo
    return True


READABLE = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)  # every archive harmonify reads uses these two
CASE_INSENSITIVE = sys.platform in ("win32", "darwin")  # file systems where bin/a and bin/A are one name
# macOS's zip tool's AppleDouble copies (Huawei's Mac tools zip has them): never written, so a single top folder stays
# the only one
MAC_METADATA = "__MACOSX"


def _plan(z: zipfile.ZipFile, windows: bool) -> tuple[list[tuple[str, zipfile.ZipInfo, int]], dict[str, str]]:
    """The folders and files to write (name, member, mode) and the links (name -> target), after refusing the whole
    archive for one unsafe member; __MACOSX/ left out."""
    seen: dict[str, tuple[zipfile.ZipInfo, int]] = {}
    for info in z.infolist():
        # one zipfile can't read (encrypted, patched data, another method): the whole archive is damaged, refused
        # before anything is written rather than a traceback half way
        if info.flag_bits & 0x61 or info.compress_type not in READABLE:
            raise zipfile.BadZipFile(f"{info.filename}: unreadable member")
        parts = [p for p in re.split(r"[/\\]", info.filename) if p not in ("", ".")]
        if _absolute(info.filename) or ".." in parts:
            raise Unsafe(info.filename)
        if not parts or parts[0] == MAC_METADATA:
            continue
        name = "/".join(parts)
        if name in seen:  # a file and a link of one name: whichever came last would win
            raise Unsafe(info.filename)
        seen[name] = (info, info.external_attr >> 16)
    links = {n: i for n, (i, mode) in seen.items() if stat.S_ISLNK(mode)}
    if any(i.file_size > 4096 for i in links.values()):  # a link's target, read into memory
        raise Unsafe(next(n for n, i in links.items() if i.file_size > 4096))
    links = {n: z.read(i).decode("utf-8") for n, i in links.items()}
    if any("\0" in target for target in links.values()):  # the OS would refuse it mid-unpack
        raise Unsafe(next(n for n, target in links.items() if "\0" in target))
    def kind(n: str) -> str:
        return "link" if n in links else "folder" if seen[n][0].is_dir() else "file"

    folded: dict[str, str] = {}
    for name in list(seen) if CASE_INSENSITIVE else ():  # where bin/a and bin/A are one entry
        other = folded.setdefault(_key(name), name)
        if other == name or kind(name) == kind(other) == "folder":
            continue
        if kind(name) == kind(other) == "file":  # Huawei's sysroot has xt_MARK.h and xt_mark.h: the first is kept,
            del seen[name]  # as an unzipper there does
            continue
        raise Unsafe(name)  # a file, folder or link in one place: whichever came last would win
    leaves = {n for n, (i, _) in seen.items() if not i.is_dir()}  # files and links: nothing is written under one
    if links and windows:  # shortcut: symlinks need admin or Developer Mode there; a copy branch if an archive needs it
        raise Unsafe(next(iter(links)))
    # a case-sensitive file system, then each fold a file system may make (the strongest and this OS's own); folded: a
    # link everywhere (walked as either file system would), a file only where names fold
    for key in dict.fromkeys((_same, _any_key, _key)):
        by = {key(n): target for n, target in links.items()}
        leaf = {key(n) for n in (leaves if key is _same or CASE_INSENSITIVE else links)}
        for name in seen:
            parts = key(name).split("/")
            if any("/".join(parts[:k]) in leaf for k in range(1, len(parts))):  # under a file, or through a link
                raise Unsafe(name)
        for name, target in links.items():
            if _absolute(target) or not _inside(name, by, key):
                raise Unsafe(name)
    return [(n, i, mode) for n, (i, mode) in seen.items() if n not in links], links


def unzip(archive: Path, dest: Path, *, windows: bool = sys.platform == "win32") -> None:
    """Unpacks a zip into `dest`: stdlib zipfile drops Unix modes and writes links as text files, so each member's
    mode comes from its external attributes; folders and files first (permission bits kept, set-uid and set-gid
    cleared, and group and other write), links last, as symlinks. Checked whole before anything is written."""
    with zipfile.ZipFile(archive) as z:
        items, links = _plan(z, windows)
        dest.mkdir(parents=True, exist_ok=True)
        for name, info, mode in items:
            path = dest / name
            if info.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = files.open_in(path.parent, path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out, z.open(info) as src:
                shutil.copyfileobj(src, out, 1 << 20)
                if not windows:
                    os.fchmod(out.fileno(), (mode & 0o755) or 0o644)  # never group/other write; no mode stored: plain
        for name, target in links.items():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, dest / name)


def zip_total(archive: Path) -> int:
    """The exact unpacked size from the zip's directory: zipfile never writes more than a member declares."""
    with zipfile.ZipFile(archive) as z:
        return sum(i.file_size for i in z.infolist())
