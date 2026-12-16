"""File writes that never leave a half-written file in place, opens and a delete that never follow a link, and the
replace every writer uses, and the marker file on every folder harmonify made for itself. On Windows,
replace and remove_tree are the only places that retry a file another program holds open."""

from __future__ import annotations

import contextlib
import errno
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

NO_SPACE = (errno.ENOSPC, errno.EDQUOT)  # a disk or a quota is full
BUSY = (5, 32, 145)  # Windows: access denied, in use by another process, folder not empty (a delete still pending)
RETRY = 2.0  # seconds a Windows replace or delete keeps trying while another program holds the file
# seconds a reader keeps trying a file another process just renamed into place: Windows refuses its open (access
# denied) while the rename's own handle is still open
BUSY_GRACE = 5.0


def writable(folder: Path | str) -> bool:
    """A real write in `folder`: os.access never says no for a folder on Windows (it reads only the read-only
    attribute, never the access list)."""
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def atomic_write(path: Path, data: bytes, *, mode: int, prefix: str, suffix: str = "") -> None:
    """Replaces `path` with `data`: a temp file beside it (random name, O_EXCL: never follows a link), fsynced, renamed
    over it (a rename never follows a link at the target), then the folder fsynced, so a power loss after the rename
    can't bring the old file back. A failed write leaves `path` as it was. The caller sweeps stale temp files (its
    `prefix`) under its own lock. Beneath a pinned folder (harmonify-data/): written through it (replace_beneath)."""
    if (top := _pin_of(path.parent)) is not None:
        return replace_beneath(top, os.path.relpath(os.path.abspath(path), top), data, mode, prefix, suffix)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            os.chmod(tmp, mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):  # never hide the real error
            os.unlink(tmp)
        raise
    fsync_dir(path.parent)


def open_in(folder: Path, name: str, flags: int, mode: int = 0o600) -> int:
    """`name` in `folder`, opened as os.open(flags, mode) would, never through a link: a link (or junction) at
    `folder` itself or at `name` is refused with an OSError. POSIX: `folder` through open_root (O_DIRECTORY and
    O_NOFOLLOW; beneath a pinned folder, reached through it) and `name` relative to it with O_NOFOLLOW. Windows:
    system/win32.open_in (the folder held, the file's real path checked)."""
    if os.name == "nt":
        from harmonify.system import win32

        open_root(folder)  # a pinned folder above it checked first: Replaced
        return win32.open_in(folder, name, flags)
    d = open_root(folder)
    assert isinstance(d, int)
    try:
        return os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=d)
    finally:
        os.close(d)


def _parts(rel: str | os.PathLike[str]) -> tuple[str, ...]:
    parts = Path(rel).parts
    if not parts or Path(rel).is_absolute() or ".." in parts:
        raise OSError(errno.EINVAL, "not a path inside its folder", str(rel))
    return parts


class Replaced(Exception):
    """A pinned folder (harmonify-data/, build-copy/) is no longer the one harmonify made: replaced, a link put in its
    place, or a folder above it replaced. Not an OSError: nothing reads it as a missing file; the step (or the run, for
    harmonify-data/) ends with its reason."""

    def __init__(self, root: Path):
        super().__init__(f"{root} is no longer the folder harmonify made")
        self.root = root


_PINS: dict[str, tuple[int, int]] = {}  # abspath -> (st_dev, st_ino), for this process


def pin(root: Path) -> None:
    """Remembers `root` (harmonify's own folder, pinned before anything else may write in it): every later open of it
    through open_root (so every walk, read and write beneath it) is checked against this device and inode. A root
    beneath a pinned folder (build-copy/ in harmonify-data/) is found through that one."""
    unpin(root)
    try:
        top = open_root(root)
    except OSError:  # gone, a link, not a folder
        raise Replaced(root) from None
    if isinstance(top, int):
        st = os.fstat(top)
        os.close(top)
    elif is_link(top) or not stat.S_ISDIR((st := os.lstat(top)).st_mode):
        raise Replaced(root)
    _PINS[os.path.abspath(root)] = (st.st_dev, st.st_ino)


@contextlib.contextmanager
def pinning(root: Path) -> Iterator[None]:
    """`root` pinned for the block (pin), unpinned after it."""
    pin(root)
    try:
        yield
    finally:
        unpin(root)


def unpin(root: Path) -> None:
    _PINS.pop(os.path.abspath(root), None)


def pinned(root: Path) -> bool:
    return os.path.abspath(root) in _PINS


def _pin_of(path: str | os.PathLike[str]) -> Path | None:
    """The nearest pinned folder `path` is or lies beneath; None for none."""
    p = os.path.abspath(path)
    top = max((r for r in _PINS if p == r or p.startswith(r.rstrip(os.sep) + os.sep)), key=len, default=None)
    return Path(top) if top is not None else None


def check(root: Path) -> None:
    """Replaced when the pinned `root` (or a pinned folder above it) isn't the one pinned any more."""
    top = open_root(root)
    if isinstance(top, int):
        os.close(top)


def open_root(root: Path, follow: bool = False) -> int | Path:
    """`root` opened as a folder: POSIX its descriptor, Windows its path. Pinned: never through a link and checked
    against the pin, Replaced when it is gone or another folder; beneath a pinned folder (work/ and records/ in
    harmonify-data/): walked from that one, never through a link; else `follow` lets a link at `root` itself lead on (a
    project folder the user named through a link)."""
    want = _PINS.get(os.path.abspath(root))
    if want is None and (top := _pin_of(root)) is not None:
        return _folder_beneath(top, Path(os.path.relpath(os.path.abspath(root), top)).parts, False)
    if os.name == "nt":  # shortcut: by path, until a by-handle walk
        if want is not None:
            try:
                st = os.lstat(root)
            except OSError:
                raise Replaced(root) from None
            if is_link(root) or (st.st_dev, st.st_ino) != want:
                raise Replaced(root)
        return Path(root)
    nofollow = 0 if follow and want is None else os.O_NOFOLLOW
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | nofollow | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        if want is not None:
            raise Replaced(root) from None
        raise
    if want is not None:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != want:
            os.close(fd)
            raise Replaced(root)
    return fd


def _folder_beneath(root: Path, parts: tuple[str, ...], make: bool) -> int | Path:
    """The folder `root`/`parts`, walked one folder at a time without following a link (made where missing when
    `make`). `root` opened through open_root (a pinned one checked). POSIX: its descriptor. Windows: its path, each
    folder on the way checked (shortcut: by path, until a by-handle walk; win32.open_in then holds the last one)."""
    top = open_root(root)
    if isinstance(top, Path):
        folder = top
        for name in parts:
            folder = folder / name
            if not os.path.lexists(folder):
                if not make:  # missing, as POSIX's os.open says it: not a link
                    raise FileNotFoundError(errno.ENOENT, "no such folder", str(folder))
                # no 0o700: Python 3.13 makes that an access list of its own, which takes nothing from its folder (a
                # private one's privacy, a sandbox's entry: a box couldn't use what harmonify made after its start)
                os.mkdir(folder)
            if is_link(folder) or not folder.is_dir():
                raise OSError(errno.ELOOP, "a link or not a folder", str(folder))
        return folder
    fd = top
    try:
        for name in parts:
            if make:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=fd)
            nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_beneath(root: Path, rel: str | os.PathLike[str], flags: int, mode: int = 0o600, *,
                 make: bool = False) -> int:
    """`rel` under `root`, opened as os.open(flags, mode) would, one folder at a time and never through a link: a
    link (or junction) at any folder on the way or at the leaf, an absolute `rel` or a `..` is refused with an OSError.
    `make`: missing folders on the way are made (mode 700), also without following links. Windows: every folder on
    the way is held without delete sharing until the leaf is open (win32.held)."""
    parts = _parts(rel)
    if os.name == "nt":
        from harmonify.system import win32

        open_root(root)  # a pinned root (build-copy/) checked first: Replaced
        with win32.held(root, parts[:-1], make) as (folder, real):
            return win32.open_in(folder, parts[-1], flags, under=real)
    fd = _folder_beneath(root, parts[:-1], make)
    try:
        return os.open(parts[-1], flags | os.O_NOFOLLOW, mode, dir_fd=fd)
    finally:
        os.close(fd)


def open_own(root: Path, rel: str | os.PathLike[str], *, append: bool = False, mode: int = 0o600) -> int:
    """harmonify's own file `rel` under `root`, a folder the AI can write in (build-copy/, work/), opened for writing
    through open_beneath (folders on the way made): emptied, or appended to with `append`. Opened non-blocking, so a
    FIFO planted there can't hang harmonify, and refused (OSError) unless it is a regular file. A hard link planted
    there (a second name for a file elsewhere) is unlinked and a new file made, so no other file is written through."""
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NONBLOCK", 0) | (os.O_APPEND if append else 0)
    fd = open_beneath(root, rel, flags, mode, make=True)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(rel))
        if st.st_nlink != 1:
            os.close(fd)
            fd = -1
            unlink_beneath(root, rel)  # the file's other name keeps it as it was
            fd = open_beneath(root, rel, flags | os.O_EXCL, mode)
        if not append:
            os.ftruncate(fd, 0)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        raise
    return fd


def read_beneath(root: Path, rel: str | os.PathLike[str], limit: int, *, single: bool = False) -> bytes | None:
    """A regular file's bytes under `root` through open_beneath (no link on the way or at the leaf), opened
    non-blocking (a FIFO can't hang it); None for anything else, a missing file or one over `limit` bytes. `single`:
    None too for a file with a second hard-link name (a file elsewhere the agent linked in)."""
    try:
        fd = open_beneath(root, rel, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        regular = stat.S_ISREG(st.st_mode)
    except BaseException:
        os.close(fd)
        raise
    if not regular:  # before os.fdopen: it raises on a folder (IsADirectoryError) and leaves the descriptor open
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as f:
        if st.st_size > limit or single and st.st_nlink != 1:
            return None
        data = f.read(st.st_size + 1)  # never `limit`: Windows takes 50 ms to make a 256 MB buffer for a small file
        after = os.fstat(f.fileno())
        snapshot = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_nlink, value.st_size,
                                  value.st_mtime_ns, value.st_ctime_ns)
        return data if len(data) == st.st_size and snapshot(st) == snapshot(after) else None


def unlink_beneath(root: Path, rel: str | os.PathLike[str]) -> None:
    """Deletes the file `rel` under `root` (a link there is unlinked itself), never through a link on the way; a
    missing one, or one behind a link, is nothing to do."""
    parts = _parts(rel)
    if os.name == "nt":
        from harmonify.system import win32

        try:
            open_root(root)  # a pinned root (build-copy/) checked first: Replaced
        except FileNotFoundError:  # nor its folder
            return
        with contextlib.suppress(OSError), win32.held(root, parts[:-1], False) as (folder, _):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(win32.long_path(os.path.join(folder, parts[-1])))
        return
    try:
        fd = _folder_beneath(root, parts[:-1], False)
    except OSError:
        return
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(parts[-1], dir_fd=fd)
    finally:
        os.close(fd)


def replace_beneath(root: Path, rel: str | os.PathLike[str], data: bytes | BinaryIO, mode: int = 0o600,
                    prefix: str = "", suffix: str = "", ready: Callable[[], None] | None = None) -> None:
    """Writes `data` as `rel` under `root` (a folder something else can write in: a sandboxed build's Gradle home,
    build-copy/), never through a link: the folders on the way walked without following one, a new temp file beside
    the target (O_EXCL, named `prefix`<random>`suffix` when given, so the caller's sweep still finds a killed write's
    leftover), fsynced, then renamed over it, which replaces a link planted there instead of following it.
    `data` may be an open file, copied in pieces. `ready` runs just before that rename (before each try on Windows);
    what it raises cancels the write."""
    import secrets

    parts = _parts(rel)
    name = parts[-1]
    tmp = f"{prefix}{secrets.token_hex(4)}{suffix}" if prefix else f".{name}.{secrets.token_hex(4)}"
    if os.name == "nt":
        from harmonify.system import win32

        open_root(root)
        with win32.held(root, parts[:-1], False) as (folder, real):
            fd = win32.open_in(folder, tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, under=real)
            try:
                with os.fdopen(fd, "wb") as f:
                    _write(f, data)
                    f.flush()
                    os.fsync(f.fileno())  # else a power loss after the rename can leave the file zero-filled
                replace(Path(folder) / tmp, Path(folder) / name, ready)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(Path(folder) / tmp)
                raise
        return
    folder = _folder_beneath(root, parts[:-1], False)
    d = folder
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=d)
        try:
            with os.fdopen(fd, "wb") as f:
                os.fchmod(f.fileno(), mode)
                _write(f, data)
                f.flush()
                os.fsync(f.fileno())
            if ready:
                ready()
            os.rename(tmp, name, src_dir_fd=d, dst_dir_fd=d)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=d)
            raise
        with contextlib.suppress(OSError):  # the rename survives a power loss (atomic_write's promise)
            os.fsync(d)
    finally:
        os.close(d)


def rename_beneath(src_root: Path, src_rel: str | os.PathLike[str], dst_root: Path,
                   dst_rel: str | os.PathLike[str]) -> None:
    """os.replace of `src_rel` under `src_root` to `dst_rel` under `dst_root`, each folder on the way walked without
    following a link (a pinned root, or one beneath it, checked: Replaced). Windows holds both parent walks until
    the rename completes."""
    s, d = _parts(src_rel), _parts(dst_rel)
    if os.name == "nt":
        from harmonify.system import win32

        open_root(src_root)
        open_root(dst_root)
        with win32.held(src_root, s[:-1], False) as (sf, _), win32.held(dst_root, d[:-1], False) as (df, _):
            return replace(Path(sf) / s[-1], Path(df) / d[-1])

    sf = _folder_beneath(src_root, s[:-1], False)
    try:
        df = _folder_beneath(dst_root, d[:-1], False)
        assert isinstance(sf, int) and isinstance(df, int)
        try:
            os.rename(s[-1], d[-1], src_dir_fd=sf, dst_dir_fd=df)
        finally:
            os.close(df)
    finally:
        if isinstance(sf, int):
            os.close(sf)


def make_beneath(root: Path, rel: str | os.PathLike[str]) -> None:
    """The folders `rel` under `root`, made where missing, never through a link (an agent-writable `root`)."""
    if os.name == "nt":
        from harmonify.system import win32

        open_root(root)  # a pinned root (build-copy/) checked first: Replaced
        with win32.held(root, _parts(rel), True):
            return
    os.close(_folder_beneath(root, _parts(rel), True))


def _write(f: BinaryIO, data: bytes | BinaryIO) -> None:
    if isinstance(data, bytes):
        f.write(data)
    else:
        shutil.copyfileobj(data, f, 1 << 20)


def replace(src: str | os.PathLike[str], dst: str | os.PathLike[str], ready: Callable[[], None] | None = None) -> None:
    """os.replace, for files and folders: a folder replaces a new name or an empty folder, never one with something
    in it (OSError), on every OS. The one place Windows retries a busy file: up to RETRY seconds while another
    program has `dst` (or `src`) open. `ready` runs before each try."""
    if os.name != "nt":
        if ready:
            ready()
        return os.replace(src, dst)
    from harmonify.system import win32

    folder = os.path.isdir(src)
    win32.keep_box_entries(dst, src)  # a sandbox let read `dst` or its folder reads what takes its place
    end = time.monotonic() + RETRY
    while True:
        if ready:
            ready()
        try:
            if not folder:
                return os.replace(src, dst)
            if os.path.isdir(dst) and not is_link(dst):  # Windows' rename never replaces a folder: as POSIX does
                with os.scandir(dst) as it:
                    if next(it, None) is not None:
                        raise OSError(errno.ENOTEMPTY, os.strerror(errno.ENOTEMPTY), os.fspath(dst))
                os.rmdir(dst)
            return os.rename(src, dst)
        except OSError as e:
            if getattr(e, "winerror", None) not in BUSY or time.monotonic() >= end:
                raise
            time.sleep(0.05)


def is_link(p: str | os.PathLike[str]) -> bool:
    """A symlink or a Windows junction: never entered or followed where a tree is walked or the agent can write."""
    return os.path.islink(p) or os.path.isjunction(p)


UNTRUSTED_MOUNT_POINT = 448  # Windows 11 26H2: a standard user's own link or junction can't be gone through
HOPS = 63  # links followed in one path before it counts as a loop, as Windows' reparse limit


def through_links(path: str | os.PathLike[str]) -> str:
    """realpath that never opens a path through a link: each link's target is read (readlink) and joined to the
    link's folder, `..` taken as text as Windows does. Raises OSError on a loop and, as Windows does (WinError
    4392), on a target that climbs past its drive's top."""
    drive, root, tail = os.path.splitroot(os.path.abspath(os.fspath(path)))
    done, todo, hops = drive + root, _names(tail)[::-1], 0
    while todo:
        here = os.path.join(done, todo.pop())
        if not is_link(here):
            done = here
            continue
        hops += 1
        if hops > HOPS:
            raise OSError(errno.ELOOP, "too many links (a loop)", os.fspath(path))
        target = os.readlink(here)
        if target.startswith("\\\\?\\UNC\\"):  # Windows' long-path forms: a share, a drive letter
            target = "\\\\" + target[8:]
        elif re.match(r"\\\\\?\\[A-Za-z]:", target):
            target = target[4:]
        elif target.startswith("\\\\?\\"):  # a volume GUID or GLOBALROOT: no path this can judge
            raise OSError(errno.EINVAL, "a link to a volume, not a path", os.fspath(path))
        if os.path.splitroot(target)[0] and not os.path.splitroot(target)[1]:  # D:rel: relative to D:'s current folder
            raise OSError(errno.EINVAL, "a link relative to another drive's current folder", os.fspath(path))
        drive, root, tail = os.path.splitroot(os.path.join(done, target))
        depth = 0
        for name in _names(tail.replace(os.altsep or os.sep, os.sep)):
            depth += -1 if name == os.pardir else name != os.curdir
            if depth < 0:
                raise OSError(errno.ENOENT, "a link climbs past its drive's top", os.fspath(path))
        done, todo = drive + root, todo + _names(os.path.normpath(tail))[::-1]
    return done


def _names(tail: str) -> list[str]:
    return [n for n in tail.split(os.sep) if n]


def in_temp(p: Path) -> bool:
    """`p` is in a temp folder, by its name or where it leads. Both AI tools' own sandboxes let every command write
    those, and a command that can write a folder above `p` can swap `p` itself, whatever protects its files."""
    temps = [tempfile.gettempdir(), *(() if sys.platform == "win32" else ("/tmp", "/var/tmp"))]
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, ValueError):
            temps.append(os.confstr(65537))  # _CS_DARWIN_USER_TEMP_DIR: the account's own, as Codex's sandbox writes
    return within(p, [t for t in temps if t])


def within(p: str | os.PathLike[str], folders: Iterable[str | os.PathLike[str]]) -> bool:
    """`p` is one of `folders` or inside one, each by its name and where it leads, as this computer's file system
    compares names (host.fold: `old/` names the folder kept as `Old/` on macOS and Windows)."""
    from harmonify.system import host

    def spots(x: str | os.PathLike[str]) -> set[Path]:
        return {Path(host.fold(os.path.abspath(x))), Path(host.fold(os.path.realpath(x)))}

    homes = {h for f in folders for h in spots(f)}
    return any(s.is_relative_to(h) for s in spots(p) for h in homes)


def followable(p: str | os.PathLike[str]) -> bool:
    """False only for a link Windows won't let anyone go through on this machine (WinError 448): kept, it would break
    every read through it. A dangling link is followable: there is just nothing behind it."""
    try:
        os.stat(p)
    except OSError as e:
        return getattr(e, "winerror", None) != UNTRUSTED_MOUNT_POINT
    return True


def follow_untrusted_links() -> None:
    """Windows: os.path.realpath (and Path.resolve) raise WinError 448 on a link the user made themselves; resolved
    with through_links instead, so every caller decides where the link leads as on any other machine. Called once, at
    harmonify's import."""
    import ntpath

    if getattr(ntpath.realpath, "harmonify", False):
        return
    plain = ntpath.realpath

    def realpath(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            return plain(path, *args, **kwargs)
        except OSError as e:
            if getattr(e, "winerror", None) != UNTRUSTED_MOUNT_POINT:
                raise
        real = through_links(os.fsdecode(path) if isinstance(path, bytes) else path)
        if kwargs.get("strict", args[0] if args else False) is True and not os.path.lexists(real):
            raise FileNotFoundError(errno.ENOENT, "no such file", real)
        return os.fsencode(real) if isinstance(path, bytes) else real

    realpath.harmonify = True  # type: ignore[attr-defined]
    ntpath.realpath = realpath


def fsync_dir(folder: Path) -> None:
    """Makes a new or renamed entry in `folder` survive a power loss. Best effort: skipped where a folder can't be
    opened (Windows) or its file system refuses a folder fsync."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


MARKER = ".harmonify-folder"
# root is a container (%ProgramData%\Harmonify): uninstall deletes only its marked children, never it recursively
KINDS = ("settings", "tools", "program", "signing", "root", "temp")
MARKER_TEXT = "Made by harmonify. harmonify uninstall deletes this folder.\nkind={kind}\n"  # the installers write it too


def mark(folder: Path, kind: str) -> None:
    """Writes harmonify's marker into `folder`. Only for a folder harmonify's own mkdir has just made: a marked
    folder is one uninstall may delete."""
    if kind not in KINDS:
        raise ValueError(f"unknown folder kind {kind!r}")
    atomic_write(folder / MARKER, MARKER_TEXT.format(kind=kind).encode("utf-8"), mode=0o644, prefix=".harmonify-folder-")


def marked(folder: Path) -> str | None:
    """The kind `folder`'s marker names; None without one. A link, a folder or anything but one known kind in the
    marker's place counts as none."""
    try:
        fd = os.open(folder / MARKER, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        text = f.read(4096).decode("utf-8", "replace")
    kinds = [line.strip()[5:] for line in text.splitlines() if line.strip().startswith("kind=")]
    return kinds[0] if len(kinds) == 1 and kinds[0] in KINDS else None


def remove_tree(root: Path, rel: str = "") -> None:
    """Deletes `root`/`rel` and everything in it. `rel` (a relative path, "" for `root` itself): no folder between
    `root` and the leaf is ever followed; a link or junction there, or at the leaf, is unlinked itself (never raised
    on) and nothing behind it is touched. Safe while something else still writes in it: POSIX names every entry
    relative to its folder's descriptor, so a folder swapped for a link mid-delete is removed as a link, its target
    untouched. Folders without read, write or enter permission (the read-only source copy, the agent's own chmods)
    are made u+rwx on their own descriptor first. A mount inside (another file system, or a bind mount of the same one)
    is left alone: EXDEV naming it. A missing path is nothing to do; anything left raises OSError naming the
    absolute path it couldn't delete. With a `rel`, `root` itself is never followed either: a link or junction there
    raises OSError naming it and is left to the caller (a tool folder that is the user's link: pass it resolved).
    Windows: _remove_windows."""
    parts = Path(rel).parts
    if os.name == "nt":
        if parts:
            try:
                open_root(root, follow=True)  # a pinned root (build-copy/) checked: Replaced, nothing deleted
            except FileNotFoundError:  # nor its folder
                return
        return _remove_windows(root, parts)
    # with `rel`, the root through open_root and never followed (a link swapped in for it: nothing behind it is
    # touched); a pinned one (build-copy/) is Replaced if swapped
    try:
        parent = open_root(root) if parts else os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:  # nor its folder
        return
    except OSError as e:
        # a link: ELOOP (macOS), ENOTDIR (Linux, O_DIRECTORY with O_NOFOLLOW), which a plain file gives too
        if parts and (e.errno == errno.ELOOP or e.errno == errno.ENOTDIR and os.path.islink(root)):
            raise OSError(e.errno, "it is a link", str(root)) from None
        raise
    assert isinstance(parent, int)
    try:
        where = root
        for name in parts[:-1]:
            where = where / name
            try:
                fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            except FileNotFoundError:
                return
            except OSError as e:
                if not isinstance(e, NotADirectoryError) and e.errno != errno.ELOOP:
                    raise OSError(e.errno, e.strerror, str(where)) from e
                if stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                    os.unlink(name, dir_fd=parent)  # a planted link: it goes, its target stays
                return
            os.close(parent)
            parent = fd
        _remove_at(parent, parts[-1] if parts else root.name, str(where / parts[-1]) if parts else str(root))
    finally:
        os.close(parent)


def _remove_at(parent: int, name: str, where: str) -> None:
    """Deletes the entry `name` in the folder `parent` (shown as `where`): a folder with its contents, anything else
    (a link included) unlinked."""
    try:
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        _remove_dir(parent, name, st.st_dev, where)
    else:
        try:
            os.unlink(name, dir_fd=parent)
        except FileNotFoundError:
            pass
        except OSError as e:
            raise OSError(e.errno, e.strerror, where) from e


def _remove_windows(root: Path, parts: tuple[str, ...]) -> None:
    """remove_tree on Windows, by path (in the long-path form: no 260-character limit). A reparse point (a junction,
    a link) is removed as a link and never entered; a volume mounted in a folder is EXDEV. Read-only attributes are
    cleared first. An entry another program holds is retried for up to RETRY seconds, then the error names it (its
    winerror kept: index.delete tells the user to close it)."""
    # shortcut: Windows walks by path, not by handle. During remove and _drop_tmp no agent process is alive (the
    # session jobs ended and refuse breakaway); hmfy rm runs during the session, where the agent's own build script
    # could swap a folder for a junction mid-delete, which gives it nothing it can't already do as the user. Upgrade
    # path: pin each folder by a handle without delete sharing and delete by handle.
    from harmonify.system import win32

    path = Path(os.path.abspath(root))
    if parts:  # the root itself is never followed either (remove_tree)
        try:
            st = os.lstat(win32.long_path(path))
        except FileNotFoundError:
            return
        if _win_link(st):
            raise OSError(errno.ELOOP, "it is a link or junction", str(path))
    for name in parts[:-1]:
        path = path / name
        try:
            st = os.lstat(win32.long_path(path))
        except FileNotFoundError:
            return
        if _win_link(st):
            return _win_delete(path, st)  # a planted link: it goes, its target stays
        if not stat.S_ISDIR(st.st_mode):
            return
    if parts:
        path = path / parts[-1]
    try:
        top = os.lstat(win32.long_path(path))
    except FileNotFoundError:
        return
    stack: list[tuple[Path, list[str] | None]] = [(path, None)]  # a folder, and its entries left once listed
    while stack:
        folder, left = stack[-1]
        if left is None:
            st = top if folder == path else os.lstat(win32.long_path(folder))
            if not stat.S_ISDIR(st.st_mode) or _win_link(st):
                stack.pop()
                _win_delete(folder, st)
                continue
            if st.st_dev != top.st_dev:
                raise OSError(errno.EXDEV, "another drive is mounted here", str(folder))
            _win_writable(folder, st)
            try:
                left = os.listdir(win32.long_path(folder))
            except FileNotFoundError:
                stack.pop()
                continue
            stack[-1] = (folder, left)
        if left:
            stack.append((folder / left.pop(), None))
        else:
            stack.pop()
            _win_retry(os.rmdir, folder)


NAME_SURROGATE = 0x20000000  # the reparse tag bit of one that names another place (IsReparseTagNameSurrogate)


def _win_link(st: os.stat_result) -> bool:
    """A reparse point that names another place (a symlink, a junction, a WSL symlink: name-surrogate tags): removed
    as a link, never entered. Other reparse points, OneDrive's Files On-Demand placeholders among them, are ordinary
    files and folders (as shutil treats them): a migrations folder under OneDrive must not make every delete refuse."""
    return bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT) and bool(st.st_reparse_tag & NAME_SURROGATE)


def _win_delete(path: Path, st: os.stat_result) -> None:
    """One entry that is never entered: a file, or a reparse point removed as a link (os.rmdir for a folder-like
    one). A volume mounted on a folder is EXDEV: its contents are another drive's."""
    from harmonify.system import win32

    if not _win_link(st):
        _win_writable(path, st)
    elif st.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT:  # a junction, or a volume mounted on a folder
        try:
            target = os.readlink(win32.long_path(path))
        except OSError:
            target = ""
        if target.startswith("\\\\?\\Volume{"):
            raise OSError(errno.EXDEV, "a drive is mounted here", str(path))
    _win_retry(os.rmdir if st.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY else os.unlink, path)


def _win_writable(path: Path, st: os.stat_result) -> None:
    """Clears the read-only attribute (the read-only source copy). Never called on a link."""
    from harmonify.system import win32

    if st.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
        win32.set_attributes(path, st.st_file_attributes & ~stat.FILE_ATTRIBUTE_READONLY)


def _win_retry(delete: Callable[[str], None], path: Path) -> None:
    from harmonify.system import win32

    end = time.monotonic() + RETRY
    while True:
        try:
            return delete(win32.long_path(path))
        except FileNotFoundError:
            return
        except OSError as e:
            if e.winerror not in BUSY or time.monotonic() >= end:
                raise OSError(e.errno, e.strerror, str(path), e.winerror) from e
            time.sleep(0.05)


def _remove_dir(top_parent: int, top_name: str, dev: int, top_where: str) -> None:
    """Deletes the folder `top_name` in `top_parent` (shown as `top_where`) and its contents, on the file system `dev`
    and the top's own mount only. A loop, not recursion: a tree deeper than Python's recursion limit is deleted too."""
    # shortcut: one open descriptor per level on the way down (as shutil.rmtree); a tree deeper than the open-files
    # limit fails with the path named, and a later remove finishes it once the limit is raised
    stack: list[tuple[int, str, int, str, list[tuple[str, bool]]]] = []  # (parent fd, name, fd, shown, entries left)
    on: tuple[int, int | None] = (dev, None)
    try:
        if (fd := _enter(top_parent, top_name, on, top_where)) is not None:
            on = (dev, _mount_id(fd))
            stack.append((top_parent, top_name, fd, top_where, items := []))  # in the stack first: always closed
            items.extend(_entries(fd, top_where))
        while stack:
            parent, name, fd, where, left = stack[-1]
            if not left:
                stack.pop()
                os.close(fd)
                try:
                    os.rmdir(name, dir_fd=parent)
                except FileNotFoundError:
                    pass
                except OSError as e:
                    raise OSError(e.errno, e.strerror, where) from e
                continue
            child, is_dir = left.pop()
            shown = os.path.join(where, child)
            if not is_dir:
                try:
                    os.unlink(child, dir_fd=fd)
                    continue
                except FileNotFoundError:
                    continue
                except IsADirectoryError:  # a folder put there since the listing
                    pass
                except OSError as e:
                    raise OSError(e.errno, e.strerror, shown) from e
            if (cfd := _enter(fd, child, on, shown)) is not None:
                stack.append((fd, child, cfd, shown, below := []))
                below.extend(_entries(cfd, shown))
    finally:
        for _, _, fd, _, _ in stack:
            os.close(fd)


def _enter(parent: int, name: str, on: tuple[int, int | None], where: str) -> int | None:
    """The folder `name` in `parent` opened, on `on` (a file system, and a mount id or None when unknown), made u+rwx
    on its own descriptor; None when it is gone or was swapped for a link or a file, which is then removed itself."""
    try:
        fd = _open_dir(parent, name, on)
    except FileNotFoundError:
        return None
    except OSError as e:
        if not isinstance(e, NotADirectoryError) and e.errno != errno.ELOOP:
            raise OSError(e.errno, e.strerror, where) from e
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=parent)
        return None
    try:
        st = os.fstat(fd)
        _same_mount(fd, st, on, where)
        if st.st_mode & 0o700 != 0o700:
            os.fchmod(fd, stat.S_IMODE(st.st_mode) | 0o700)
    except OSError as e:
        os.close(fd)
        raise OSError(e.errno, e.strerror, where) from e
    return fd


def _entries(fd: int, where: str) -> list[tuple[str, bool]]:
    try:
        with os.scandir(fd) as it:
            return [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
    except OSError as e:
        raise OSError(e.errno, e.strerror, where) from e


def _same_mount(fd: int, st: os.stat_result, on: tuple[int, int | None], where: str) -> None:
    """EXDEV unless the folder `fd` is on `on`: a mount inside (a bind mount of the same file system too) is not this
    migration's to delete, nor to change the mode of."""
    if st.st_dev != on[0] or (on[1] is not None and (mnt := _mount_id(fd)) is not None and mnt != on[1]):
        raise OSError(errno.EXDEV, "another file system is mounted here", where)


def _open_dir(parent: int, name: str, on: tuple[int, int | None]) -> int:
    """The folder `name` in `parent`, opened without following a link. One it can't open for lack of permission gets
    u+rwx first, through _own_mode, and must still be the same folder when opened."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=parent)
    except PermissionError:
        ino = _own_mode(parent, name, on)
    fd = os.open(name, flags, dir_fd=parent)
    if os.fstat(fd).st_ino != ino:
        os.close(fd)
        raise OSError(errno.ESTALE, "replaced while being deleted", name)
    return fd


def _own_mode(parent: int, name: str, on: tuple[int, int | None]) -> int:
    """Adds u+rwx to the folder `name` in `parent` without following a link, unless it is a mount (EXDEV, its mode
    untouched); its inode. Linux: an O_PATH descriptor needs no permission on the folder, and chmod through
    /proc/self/fd changes that very inode. macOS has no O_PATH: chmod by name, never through a link, and the same
    folder before and after (the caller's open checks the inode once more)."""
    if not hasattr(os, "O_PATH"):
        st = os.lstat(name, dir_fd=parent)
        if not stat.S_ISDIR(st.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "not a folder", name)
        if st.st_dev != on[0]:  # macOS has no bind mounts: st_dev tells a mount
            raise OSError(errno.EXDEV, "another file system is mounted here", name)
        # 0o700, not its bits plus 0o700: a folder swapped in meanwhile can then only lose permissions
        os.chmod(name, 0o700, dir_fd=parent, follow_symlinks=False)
        if os.lstat(name, dir_fd=parent).st_ino != st.st_ino:
            raise OSError(errno.ESTALE, "replaced while being deleted", name)
        return st.st_ino
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):  # swapped for a link: the caller's open then removes it as one
            raise NotADirectoryError(errno.ENOTDIR, "not a folder", name)
        _same_mount(fd, st, on, name)
        os.chmod(f"/proc/self/fd/{fd}", stat.S_IMODE(st.st_mode) | 0o700)
        return st.st_ino
    finally:
        os.close(fd)


def _mount_id(fd: int) -> int | None:
    """The mount the folder `fd` is on, None where it can't be told. Linux: `mnt_id:` in /proc/self/fdinfo, which
    tells a bind mount from its own file system where st_dev can't. Elsewhere None: st_dev decides (macOS has no
    bind mounts)."""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as f:
            for line in f:
                if line.startswith("mnt_id:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None
