"""A fix run's copy of the finished project: the project stays at the top, where the customer may have it open
in DevEco Studio, and the AI works on a copy in work/migrated (`copy_in`). The manifest in records/ (`BASE`) keeps
each file's hash in both at that moment, so the finish can tell what the AI changed from what the customer changed and
update the project's files in place (`update`), never moving the folder (Windows refuses that while a program runs in
it). Records: `kept-changes` (the folder holding the customer's versions of files both changed), `own-changes` (the
customer's own changes stayed, so the project at the top isn't the one harmonify built and checked)."""

from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import json
import os
import shutil
import stat
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from harmonify.migration import endings, project_signing, records
from harmonify.migration.layout import Migration
from harmonify.system import files

BASE = "fix-base.json"
COPYING = ".migrated-copy"  # in work/: the copy while it is made, renamed to migrated only once whole
LIMIT = 1 << 30  # bytes of one customer file read whole: a bigger one they changed is moved aside whole
BUSY = (5, 32)  # Windows: access denied, sharing violation: another program holds the file open just then
SYSTEM = {".DS_Store", "Thumbs.db", "desktop.ini"}  # Finder and Explorer write them in any folder they show
TOOLS = {"oh-package-lock.json5", "local.properties"}  # DevEco Studio and ohpm rewrite them: never a customer change


def left_out(folder: str, names: list[str]) -> set[str]:
    """What neither the copy nor the finish's update touches: version control, the IDE's folders, what Finder and
    Explorer write, build output and DevEco Studio's previewer output (only beside a hvigorfile.ts, the top and each
    module, as install's copy: deeper, a `build` folder is source code)."""
    from harmonify.migration import scaffold  # scaffold imports the loop, which imports fix, which imports this

    module = os.path.isfile(os.path.join(folder, "hvigorfile.ts"))
    system = {n for n in names if n in SYSTEM or n.startswith("._")}  # ._: macOS's companion files off APFS
    return scaffold._ignore(folder, names) | system | ((endings.SKIP | {".preview"}) & set(names) if module else set())


def _raise(e: OSError) -> None:
    raise e


def _hash(path: str) -> str:
    h = hashlib.sha256()
    if files.is_link(path):
        h.update(b"link " + os.fsencode(os.readlink(path)))
    else:
        endings._hash_file(h, path)
    return h.hexdigest()


def hashes(root: Path) -> dict[str, str]:
    """Each file and link in scope under `root`, relative with /, by its content's hash (a link by its target), never
    entering a link or a junction. A folder it can't read raises: its files must never count as deleted."""
    out: dict[str, str] = {}
    for folder, dirs, names in os.walk(root, onerror=_raise):
        gone = left_out(folder, dirs + names)
        links = [d for d in dirs if files.is_link(os.path.join(folder, d))]
        dirs[:] = [d for d in dirs if d not in gone and d not in links]
        for name in names + links:
            if name in gone:
                continue
            path = os.path.join(folder, name)
            out[Path(path).relative_to(root).as_posix()] = _hash(path)
    return out


def copy_in(m: Migration, top: Path) -> None:
    """`top` copied to work/migrated for the AI, harmonify's signing config dropped from the copy, and the
    manifest written before the copy takes its name: a stop at any point leaves `top` as it was and a retry starts
    over. The top is hashed first, so a file the customer saves during the copy counts as their change. OSError (a
    file it can't read) or ConfigError (a full disk: migrate.copy_space; a build profile it can't read)."""
    from harmonify.migration import own_project, scaffold  # not at import: they import the finish, which imports this

    if os.path.lexists(m.work / COPYING):
        files.remove_tree(m.work, COPYING)
    (m.records / own_project.FIXED).unlink(missing_ok=True)  # a killed copy's: this copy keeps theirs as they are now
    theirs = hashes(top)
    need = sum(os.lstat(top / rel).st_size for rel in theirs)
    if need > shutil.disk_usage(m.work).free - scaffold.SPARE:
        raise scaffold.copy_space(m, need)
    try:
        scaffold._copy(top, m.work / COPYING, skip=left_out)
        project_signing.drop(m, m.work / COPYING)
        own_project.take_out(m, m.work / COPYING)  # the customer's own signing settings too
        ours = hashes(m.work / COPYING)
        data = {"files": {rel: [theirs.get(rel), ours.get(rel)] for rel in sorted(theirs.keys() | ours.keys())}}
        files.atomic_write(m.records / BASE, json.dumps(data).encode(), mode=0o600, prefix=".fix-base-")
        files.replace(m.work / COPYING, m.work / "migrated")
        files.fsync_dir(m.work)
    except BaseException as e:
        with contextlib.suppress(OSError):  # the half copy, with the signing config it may still hold
            if os.path.lexists(m.work / COPYING):
                files.remove_tree(m.work, COPYING)
        if isinstance(e, Exception) and scaffold._no_space(e):
            raise scaffold.copy_space(m, need) from None
        raise


def changed(m: Migration, top: Path, rel: str) -> tuple[bool, bool]:
    """(the AI changed `rel`, the customer changed it too) since the fix started, as `update` tells them apart: one at
    the top that is the AI's already (a rerun after a stop) is the customer's unchanged."""
    top0, ai0 = (base(m) or {}).get(rel, (None, None))
    now, ai = (_hash(str(root / rel)) if os.path.lexists(root / rel) else None for root in (top, m.work / "migrated"))
    return ai is not None and ai != ai0, now not in (top0, ai)


def base(m: Migration) -> dict[str, tuple[str | None, str | None]] | None:
    """The manifest: each path's hash at the top and in the AI's copy when the fix started; None without one."""
    try:
        data = json.loads((m.records / BASE).read_bytes())
    except FileNotFoundError:
        return None
    return {rel: (pair[0], pair[1]) for rel, pair in data["files"].items()}


def update(m: Migration, top: Path) -> str:
    """The finish of a fix run: `top` brought up to work/migrated file by file. Per path: already the same, or the AI
    didn't change it (the customer's version stays): nothing; the customer didn't change it: the AI's; both did: the
    customer's saved first in a folder beside the project, recorded before anything is overwritten; so is a save since
    the scan, found again just before its file is replaced or deleted. A file of theirs too big to read whole, or one
    where the AI's folder goes, or a folder of theirs where the AI's file goes, is moved there whole. Deletions go
    first, so a name that only changed case (one file where names ignore case) or a folder that became a file is
    written after the old one is gone. Every write and delete goes through no link. Repeatable: a rerun finds what it
    wrote equal. Returns that folder's name, "" when there was nothing to keep."""
    was, theirs, ours = base(m) or {}, hashes(top), hashes(m.work / "migrated")
    aside, deletes, writes, mixed = kept(m), [], [], False

    def place(rel: str) -> Path:  # the folder for the customer's versions, recorded before anything is overwritten
        nonlocal aside
        if not aside:
            aside = f"{top.name}-your-changes-{time.strftime('%Y%m%d-%H%M%S')}"
            records.append(m, "kept-changes", sync=True, folder=aside)
            if kept(m) != aside:  # records.append never raises: a full disk shows here
                raise OSError(errno.ENOSPC, "the record of the kept files couldn't be written", str(m.records))
        with _named(m.folder / aside, rel):
            (m.folder / aside).mkdir(exist_ok=True)
            if "/" in rel:
                files.make_beneath(m.folder / aside, Path(rel).parent)
        return m.folder / aside

    def keep(rel: str, data: bytes) -> None:
        dest = place(rel)
        with _named(dest, rel):
            _keep(dest, rel, data)

    def move(rel: str) -> None:  # what the customer has at `rel`, moved whole into the kept folder
        dest, name, n = place(rel), rel, 1
        while os.path.lexists(dest / name):
            n += 1
            name = f"{rel}.{n}"
        with _named(top, rel):
            _writable(top, rel)
            files.rename_beneath(top, rel, dest, name)

    def late(rel: str) -> None:  # DevEco Studio saves on its own: a save since the scan is kept like any other
        with _named(top, rel):
            data = files.read_beneath(top, rel, LIMIT)
            if data is None and _readable_size(top / rel):  # held, or saved while read: never replaced unseen
                if os.name == "nt":
                    from harmonify.system import win32

                    win32.held_by_another(top / rel)  # finish.in_use
                os.close(os.open(top / rel, os.O_RDONLY | getattr(os, "O_BINARY", 0)))  # the account may not read it
                raise OSError(errno.EAGAIN, "it changed while harmonify read it", str(top / rel))
        if data is not None and hashlib.sha256(data).hexdigest() != theirs.get(rel) and Path(rel).name not in TOOLS:
            keep(rel, data)

    for rel in sorted(was.keys() | ours.keys() | theirs.keys()):
        top0, ai0 = was.get(rel, (None, None))
        now, ai = theirs.get(rel), ours.get(rel)
        if now == ai or ai == ai0:
            mixed = mixed or now not in (ai, top0) and Path(rel).name not in TOOLS  # the customer's change stays
            continue
        if now not in (None, top0) and Path(rel).name not in TOOLS:  # the customer changed it too: kept first
            if (data := files.read_beneath(top, rel, LIMIT)) is not None:
                keep(rel, data)
            elif os.path.lexists(top / rel):  # too big to read whole
                move(rel)
        (deletes if ai is None else writes).append(rel)
    for rel in deletes:
        late(rel)
        with _named(top, rel):
            _writable(top, rel)
            _unlink(top, rel)
    # every path the AI's copy no longer has, those a stopped run deleted already too: a folder that became a file
    for folder in sorted({Path(rel).parent for rel in was if rel not in ours}, key=lambda p: len(p.parts), reverse=True):
        # emptied, and the AI has no folder there: gone too, up to the first that isn't empty
        while folder.parts and not (m.work / "migrated" / folder).is_dir() and not _linked(top, folder):
            if (top / folder).is_dir():  # else gone already (a stopped run removed it, or the AI's file is there)
                _writable(top, folder.as_posix())
                _clear_system(top, folder)
                try:
                    (top / folder).rmdir()
                except OSError:  # not empty: the customer's files, or what the copy left out
                    break
            folder = folder.parent
    for rel in writes:
        for q in [*reversed(Path(rel).parents)][1:]:  # a file of the customer's where the AI's folder goes
            if os.path.isfile(top / q) and not _linked(top, q):
                move(q.as_posix())
        if (top / rel).is_dir() and not _linked(top, Path(rel)):  # the customer's folder where the AI's file goes
            move(rel)
        with _named(top, rel):
            _put(m, top, rel, functools.partial(late, rel))
    if mixed and not _since_fix(m, "own-changes"):
        records.append(m, "own-changes", sync=True)
    return aside


@contextlib.contextmanager
def _named(root: Path, rel: str) -> Iterator[None]:
    """An error names the customer's file in full, never a helper's temp file or a name relative to a folder."""
    try:
        yield
    except OSError as e:
        e.filename, e.filename2 = str(root / rel), None
        raise


def _clear_system(top: Path, folder: Path) -> None:
    """Finder's and Explorer's files deleted from a folder the AI removed when nothing else is left in it, so the
    folder goes too (a file of the AI's may take its name); a held one stops the finish (finish.in_use)."""
    with os.scandir(top / folder) as found:
        entries = list(found)
    if entries and all((e.name in SYSTEM or e.name.startswith("._")) and e.is_file(follow_symlinks=False)
                       for e in entries):
        for e in entries:
            rel = f"{folder.as_posix()}/{e.name}"
            with _named(top, rel):
                _writable(top, rel)
                _unlink(top, rel)


def _unlink(top: Path, rel: str) -> None:
    """`rel` deleted under `top`, never through a link on the way. A refusal (another program holds the file) raises,
    so the finish stops (finish.in_use) and the continue deletes it: Windows' unlink_beneath would say nothing, so there
    the folders on the way are held as it holds them (none can be swapped meanwhile) and the error is kept."""
    if os.name != "nt":
        return files.unlink_beneath(top, rel)
    from harmonify.system import win32

    *parts, name = Path(rel).parts
    with contextlib.suppress(FileNotFoundError), win32.held(top, tuple(parts), False) as (folder, _):
        os.unlink(win32.long_path(os.path.join(folder, name)))


def _linked(top: Path, folder: Path) -> bool:
    """A link or junction at `folder` under `top` or on its way there (the AI's own link a stopped update wrote)."""
    return any(files.is_link(top / q) for q in (folder, *folder.parents) if q.parts)


def _keep(aside: Path, rel: str, data: bytes) -> None:
    """The customer's version of `rel` saved in `aside`, beside any other version of theirs saved there before (a
    finish that stopped, then they saved the file again): `rel`, then `rel`.2, .3 and on; one already there is kept."""
    name, n = rel, 1
    while (have := files.read_beneath(aside, name, LIMIT)) is not None or os.path.lexists(aside / name):
        if have == data:
            return
        n += 1
        name = f"{rel}.{n}"
    files.replace_beneath(aside, name, data, mode=0o644)


def _writable(top: Path, rel: str) -> None:
    """The owner's write permission where `rel` is replaced, made or removed: on the folders on its way (POSIX: a
    copy of the read-only source/ keeps its modes) and on the file itself (Windows replaces and deletes no read-only
    file)."""
    for p in (top / rel, *(top / q for q in Path(rel).parents)):
        with contextlib.suppress(FileNotFoundError):
            st = os.lstat(p)
            if not stat.S_ISLNK(st.st_mode) and not files.is_link(p) and not st.st_mode & stat.S_IWUSR:
                os.chmod(p, stat.S_IMODE(st.st_mode) | stat.S_IWUSR)


def _put(m: Migration, top: Path, rel: str, ready: Callable[[], None]) -> None:
    """The AI's file or link at `rel` written into `top`, read and written never through a link (work/ is the
    agent's), with its mode; a file another program holds open just then (Windows refuses the swap, not a write) is
    written in place, which a rerun of the finish repeats if it is cut off. `ready` runs just before `rel` is
    replaced."""
    src = m.work / "migrated" / rel
    _writable(top, rel)  # the folders already there first: a new one may go under a read-only one
    if "/" in rel:
        files.make_beneath(top, Path(rel).parent)
        _writable(top, rel)
    if files.is_link(src):
        ready()
        files.unlink_beneath(top, rel)
        os.symlink(os.readlink(src), top / rel)
        return
    fd = files.open_beneath(m.work, f"migrated/{rel}", os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                            | getattr(os, "O_BINARY", 0))  # copied in pieces: any size
    with os.fdopen(fd, "rb") as data:
        st = os.fstat(data.fileno())
        if not stat.S_ISREG(st.st_mode):  # swapped for something else since it was hashed
            raise OSError(errno.EINVAL, "not a regular file harmonify can copy", str(src))
        try:
            files.replace_beneath(top, rel, data, mode=stat.S_IMODE(st.st_mode) | stat.S_IWUSR, ready=ready)
        except OSError as e:
            if getattr(e, "winerror", None) not in BUSY:
                raise
            ready()  # again: the refused swap may have come before it ran
            data.seek(0)
            fd = files.open_beneath(top, rel, os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "wb") as f:
                shutil.copyfileobj(data, f, 1 << 20)


def _readable_size(path: Path) -> bool:
    """A regular file small enough for read_beneath (a bigger one can't be checked)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size <= LIMIT


def _since_fix(m: Migration, kind: str) -> list[dict]:
    """The records of `kind` in the newest fix run (a finish cut off and continued included)."""
    recs = records.read(m)
    fixes = [i for i, r in enumerate(recs) if r.get("type") == "fix"]
    return [r for r in recs[fixes[-1] if fixes else len(recs):] if r.get("type") == kind]


def kept(m: Migration) -> str:
    """The folder `update` kept the customer's versions in; "" when it kept none."""
    return str(next(reversed(_since_fix(m, "kept-changes")), {}).get("folder", ""))


def own(m: Migration) -> bool:
    """The customer's own changes stayed in the project, so harmonify's final build and checks ran without them."""
    return bool(_since_fix(m, "own-changes"))


def done(m: Migration) -> None:
    """The AI's copy, then the manifest, gone once the finish is recorded: while the manifest is there, a rerun
    knows the project at the top was updated already and only finishes this (finish.finish)."""
    if os.path.lexists(m.work / "migrated"):
        files.remove_tree(m.work, "migrated")
    with contextlib.suppress(FileNotFoundError):
        os.remove(m.records / BASE)
