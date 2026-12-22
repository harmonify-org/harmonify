"""Makes one app's migration folder: a read-only copy of the project, the agent's copy without the files the AI may
not read, the HarmonyOS app template (or the customer's own project) and the record. Built in a hidden .setup folder
beside its final place, then renamed: a failed setup never leaves a half-made folder."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

from harmonify import config, messages
from harmonify.agent.hmfy import locks, resources
from harmonify.android import withhold
from harmonify.android.project import Project, Variant, fingerprint, needs_name_check, skip, windows_names
from harmonify.android.withhold import Withheld
from harmonify.ios import pdf_image, sf_symbol
from harmonify.messages import t
from harmonify.migration import git_history, layout, log
from harmonify.migration.agent_loop import ORIGINAL_APK, PKG, _version, migration_lock, write_agent_files
from harmonify.migration.layout import Migration
from harmonify.migration.rules import SOURCE_FILES
from harmonify.system import files, host

TEMPLATE_NAME = "com.example.harmonify"  # a new migration's bundle name until its signing profile is given
TEMPLATE_BUNDLE = f'"bundleName": "{TEMPLATE_NAME}"'
SCAFFOLD = log.logger("scaffold")
SETUP = re.compile(r"\..+_\d{8}-\d{6}\.setup")  # a migration folder while it is built, or a zip being unpacked


def set_bundle(app_json5: str, bundle: str) -> str:
    """The template's AppScope/app.json5 with the signing profile's bundle name (the phone installs only that)."""
    if app_json5.count(TEMPLATE_BUNDLE) != 1:
        sys.exit(f"the app template's AppScope/app.json5 doesn't hold exactly one {TEMPLATE_BUNDLE}")
    return app_json5.replace(TEMPLATE_BUNDLE, f'"bundleName": {json.dumps(bundle)}')


def _inside(top: str, path: str) -> bool:
    try:
        return os.path.commonpath([top, path]) == top
    except ValueError:  # another drive (Windows): outside
        return False


def drop_outside_links(root: Path) -> list[tuple[str, str, bool]]:
    """The project is untrusted: a link whose target, fully resolved (chains, dangling links), is outside it is
    removed, never followed, and so is a loop (Android's scan calls it a link out); links that stay inside are kept,
    unless Windows won't let anyone follow them on this machine (files.followable). Returns (name, target, outside)
    of each removed link."""
    top = os.path.realpath(root)  # realpath, not resolve(): a link loop raises in resolve() on Python 3.12

    def outside(p: Path) -> bool:
        try:
            if not _inside(top, os.path.realpath(p)):
                return True
        except OSError:  # Windows follows no link that climbs past the drive's top (WinError 4392): nobody can use it
            return True
        try:
            os.stat(p)
        except OSError as e:  # a dangling link is kept: nothing is behind it
            return e.errno == errno.ELOOP or getattr(e, "winerror", None) == 1921  # Windows: ERROR_CANT_RESOLVE_FILENAME
        return False

    bad = [(p, out) for p in root.rglob("*") if p.is_symlink() and ((out := outside(p)) or not files.followable(p))]
    dropped = []
    for p, out in bad:  # decided before any removal: a chain through a removed link would otherwise look inside
        # repr-style escapes: names from an untrusted project must not put control characters on the terminal
        # the name with / on every OS: ascii() would double each of Windows' backslashes
        name, target = (ascii(s)[1:-1] for s in (p.relative_to(root).as_posix(), os.readlink(p)))
        dropped.append((name, target, out))
        p.unlink()
    return dropped


def read_only(root: Path) -> None:
    for p in [root, *root.rglob("*")]:
        if not p.is_symlink():
            p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def remove(folder: Path) -> None:
    """Delete a folder with read-only parts (a source copy), never through a link. Best effort: it also runs on the
    way out of a failed setup, where an error here would hide the real one."""
    try:
        files.remove_tree(folder)
    except OSError:
        pass


SETUP_LOCK = "setup.lock"  # in a .setup folder's harmonify-data: held by the migrate building it, until its rename
SPARE = 10**9  # a copy or an unpacked zip must leave this much free on the migrations disk
LISTED = 200  # withheld files named in the record; the count says how many there are


def sweep(migrations: Path) -> None:
    """Deletes the .setup folders a killed migrate left (a creation, or a zip's unpack); migrate calls it at its input
    step, before any free-space check. The shared lock is per settings folder but a migrations folder can be shared,
    so a .setup whose lock is held belongs to a live migrate and stays; so does one made this minute whose lock isn't
    there yet (its maker is between mkdir and taking it)."""
    try:
        left = list(migrations.iterdir())
    except OSError:  # no migrations folder yet
        return
    for p in left:
        if SETUP.fullmatch(p.name) and p.is_dir() and not p.is_symlink():
            lock = p / layout.DATA / SETUP_LOCK
            if locks.held(lock) is not None:
                continue
            try:
                young = not os.path.lexists(lock) and time.time() - p.lstat().st_mtime < 60
            except OSError:  # gone meanwhile
                continue
            if not young:
                _unflag(p)  # a kill skipped _copy's own: its half copy still has a Finder-locked file's flags
                remove(p)


def new_setup(migrations: Path, stem: str) -> Path:
    """Makes the hidden folder a zip named `stem` is unpacked in, named for the sweep's pattern whatever the name
    (spaces, non-ASCII): the first free second. The caller takes setup_lock at once."""
    when = datetime.now().astimezone()
    for _ in range(60):
        folder = migrations / f".{layout.folder_name([stem], when)}.setup"
        try:
            os.mkdir(folder, 0o700)
            return folder
        except FileExistsError:  # another migrate's, under another settings folder
            when += timedelta(seconds=1)
        except OSError as e:  # a read-only migrations folder, an I/O error
            raise config.unwritable(migrations, e) from None
    from harmonify.terminal import printable  # not at import: terminal is the UI layer

    sys.exit(f"no free folder name for {printable(stem)} in {printable(str(migrations))}; try again in a minute")


@contextlib.contextmanager
def setup_lock(folder: Path) -> Iterator[None]:
    """The lock of a .setup folder, held from its making until its rename (or its deletion): sweep() leaves it. A
    sweep that deleted the folder between the lock file's open and its flock is caught by its path no longer
    holding the locked file (as layout.take_run_lock does)."""
    path = folder / layout.DATA / SETUP_LOCK
    gone = f"no free folder name for {folder.name.removeprefix('.').removesuffix('.setup')} in {folder.parent}; " \
           "try again in a minute"
    with contextlib.ExitStack() as stack:
        try:
            fd = stack.enter_context(locks.lock(path, "migration setup", wait=0))
            here = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:  # the folder went before the open or the stat
            sys.exit(gone)
        locked = os.fstat(fd)
        if (here.st_dev, here.st_ino) != (locked.st_dev, locked.st_ino):
            sys.exit(gone)
        yield


def size(n: float, up: bool = False) -> str:
    """A need rounds up and what is free rounds down, so a refusal never reads "needs 1.0 GB, and 1.0 GB is free"."""
    r = math.ceil if up else math.floor
    return f"{r(n / 1e8) / 10:.1f} GB" if n >= 1e9 else f"{max(int(up), r(n / 1e6))} MB"  # a need is never 0 MB


def copy_space(m: Migration, need: int) -> config.ConfigError:
    """A copy of `need` bytes into the migration doesn't fit with SPARE left over: migrate.copy_space."""
    return config.ConfigError.keyed("migrate.copy_space", folder=m.data, need=size(need + SPARE, up=True),
                                    free=size(shutil.disk_usage(m.data).free))


def _special(path: str) -> bool:
    """A socket, FIFO or device: never copied (a FIFO or /dev/zero-like node would hang or fill the copy)."""
    try:
        mode = os.lstat(path).st_mode
    except OSError:  # unreadable: the copy itself says so
        return False
    return not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode))


def _ignore(folder: str, names: list[str]) -> set[str]:
    # a junction (Windows) too: copytree would walk into it and copy files from outside the project
    return skip(folder, names) | {n for n in names if _special(p := os.path.join(folder, n)) or os.path.isjunction(p)}


def _tree(root: Path) -> tuple[int, list[str]]:
    """The copy's size (regular files outside what the copy skips) and every entry it copies, relative with /."""
    total, copied = 0, []
    for d, dirs, names in os.walk(root):
        dropped = _ignore(d, dirs + names)
        here = Path(d).relative_to(root)
        copied += [(here / n).as_posix() for n in dirs + names if n not in dropped]
        dirs[:] = [n for n in dirs if n not in dropped and not os.path.islink(os.path.join(d, n))]
        for n in names:
            with contextlib.suppress(OSError):
                if n not in dropped and stat.S_ISREG((st := os.lstat(os.path.join(d, n))).st_mode):
                    total += st.st_size
    return total, copied


SPACE = {errno.ENOSPC, errno.EDQUOT}


class _NoSpace(Exception):
    pass


class _Unreadable(Exception):
    pass


def _copy_file(src: str, dst: str) -> object:
    """copy2 whose failures stop the copy at once, saying which: copytree would only gather them."""
    try:
        return shutil.copy2(src, dst)
    except OSError as e:
        if e.errno in SPACE:
            raise _NoSpace from e
        if e.filename == dst and e.filename2 is None:  # the copy's own side: not the project's fault
            raise
        raise _Unreadable(src) from e


def _refused(path: str | os.PathLike, cause: BaseException | None) -> config.ConfigError:
    """The project can't be read at `path`: macOS's privacy setting (its folder named), else its permissions."""
    if folder := host.privacy_folder(path, cause):
        return config.ConfigError.keyed("privacy.folder.macos", path=path, folder=folder)
    return config.ConfigError.keyed("migrate.copy_unreadable", path=path)


def _entries(e: shutil.Error) -> list[tuple[str, str, str]]:
    """copytree's gathered failures: (source, destination, the OSError's text)."""
    return e.args[0] if e.args and isinstance(e.args[0], list) else []


def _no_space(e: BaseException) -> bool:
    """A full disk or quota, also inside copytree's gathered failures (which keep only the text)."""
    if isinstance(e, shutil.Error):
        return any(re.match(rf"\[Errno ({'|'.join(map(str, SPACE))})\]", why) for _, _, why in _entries(e))
    return isinstance(e, _NoSpace) or (isinstance(e, OSError) and e.errno in SPACE)


def _unflag(top: Path) -> None:
    """macOS: copy2 copies BSD flags, so a file locked in Finder (UF_IMMUTABLE) stays locked in the copy, which then
    can't be made read-only, deleted or swept. Every flag of the copy is cleared, never one of the project's."""
    if sys.platform != "darwin" or not hasattr(os, "chflags"):
        return
    for folder, dirs, names in os.walk(top):
        for n in dirs + names:
            with contextlib.suppress(OSError):
                os.chflags(os.path.join(folder, n), 0, follow_symlinks=False)
    with contextlib.suppress(OSError):
        os.chflags(top, 0, follow_symlinks=False)


def _copy(root: Path, dest: Path, drop: frozenset[str] = frozenset(), skip: Callable[[str, list[str]], set[str]] = _ignore
          ) -> None:
    """`drop`: paths relative to `root` (with /) left out too; `skip`: the names left out in each folder."""
    def ignore(folder: str, names: list[str]) -> set[str]:
        here = Path(folder).relative_to(root)
        return skip(folder, names) | {n for n in names if (here / n).as_posix() in drop}

    try:
        shutil.copytree(root, dest, ignore=ignore, symlinks=True, copy_function=_copy_file)
    except _Unreadable as e:
        raise _refused(e.args[0], e.__cause__) from None
    except shutil.Error as e:  # a folder it couldn't list, make or set the times of
        source = [s for s, d, why in _entries(e) if repr(d) not in why]  # a failure that names the source
        if _no_space(e) or not source:
            raise  # create() says a full disk, or that it can't write to the migrations folder
        why = next(w for s, _, w in _entries(e) if s == source[0])
        raise _refused(source[0], PermissionError(errno.EPERM, why) if why.startswith("[Errno 1]") else None) from None
    except OSError as e:
        if e.errno in SPACE or e.filename == os.fspath(dest):
            raise
        raise _refused(e.filename or root, e) from None
    finally:  # a half copy too: create()'s cleanup and sweep() delete it
        _unflag(dest)


def derive_source(m: Migration, w: Withheld) -> list[str]:
    """work/source from original/: without the withheld files, secret-looking properties values replaced, the list
    for the agent beside them; read-only. Built as work/.source-tmp and renamed, inside the .setup folder. Returns the
    English log lines (a project file named like the list, replaced)."""
    tmp, lines = m.work / ".source-tmp", []
    _copy(m.original, tmp, frozenset(f.path for f in w.files))
    drop_outside_links(tmp)  # a link that led into original/ from here would reach a withheld file
    for path, _ in w.replaced:
        data, _ = withhold.rewrite(path, (m.original / path).read_bytes())
        (tmp / path).unlink()
        (tmp / path).write_bytes(data)
    if w.files or w.replaced:
        listing = tmp / withhold.LISTING
        if os.path.lexists(listing):
            listing.unlink()
            lines.append(f"replaced the project's own {withhold.LISTING} in source/ with harmonify's list")
        # a lone surrogate (a JSON key "\ud800") or a non-UTF-8 file name: written escaped, never a crash
        listing.write_text(withhold.listing(w), encoding="utf-8", errors="backslashreplace")
    files.replace(tmp, m.work / "source")  # first: macOS won't move a folder it can't write to (its ".." entry)
    read_only(m.work / "source")  # still inside the .setup folder: a killed migrate leaves nothing half-done
    return lines


def create(project: Project, variant: Variant, apk: Path | None, bundle: str, staged: Path | None = None,
           origin: Path | None = None, *, run: dict[str, object], answers: dict[str, str] | None = None,
           platform: str = "android", into: Path | None = None, own_signing: bool = False,
           skip_existing: bool = False) \
        -> tuple[Migration, dict[str, object]]:
    """Makes the migration of `variant` and returns it with its record; the caller holds the shared lock and swept old
    .setup folders. `staged`: a zip's .setup folder (setup_lock held), renamed instead of copied. `into`: the
    customer's own HarmonyOS project, copied and built here; one that doesn't build raises ConfigError and leaves no
    migration. The fingerprint and hashes recorded are the copy's, so they say exactly what was copied."""
    # resolved, as the loop names Claude Code's folder from the resolved path: a linked folder may be longer
    own = not config.value("migrations_dir")  # the default folder is harmonify's own
    migrations = config.private_dir(config.migrations_dir(), own=own).resolve()
    config.claude_safe(migrations, 80)  # a ConfigError exits with its text
    shown = origin.stem if origin else project.root.name
    names = [project.label or "", shown, (variant.app_id or "").rpartition(".")[2]]
    when = datetime.now().astimezone()
    for _ in range(60):  # the same app made twice within a second: the next free second
        m = Migration(migrations / layout.folder_name(names, when))
        if not os.path.lexists(m.folder) and (staged or not os.path.lexists(migrations / f".{m.name}.setup")):
            break
        when += timedelta(seconds=1)
    else:
        sys.exit(f"no free folder name for {m.name} in {migrations}; try again in a minute")
    config.claude_safe(m.work, 0)  # the agent's folder, where its sessions run
    record: dict[str, object] = {
        "format": layout.OPEN_FORMAT, "id": uuid.uuid4().hex, "app": project.label or shown,
        "created": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "harmonify": _version(),
        "project": str(origin or project.root.resolve()), "app_id": variant.app_id or "", "module": variant.module,
        "variant": variant.name, "source_platform": platform, "language": messages.language(), "source_device": "emulator", "source_apk": False, "fingerprint": "",
        "app_version": variant.version_name or "",
        # the migration keeps these kinds (an iOS app's only on a Mac, where ios_device is a setting)
        "run": run | {"android_device": config.get("android_device")[0]}
        | ({"ios_device": "iphone" if config.value("ios_device") == "iphone" else "simulator"} if platform == "ios" else {}),
    }
    if answers is not None:
        record["answers"] = answers
    if variant.target:
        record["target"] = list(variant.target)
    total, copied = _tree(project.root)
    if needs_name_check() and not staged:  # names this computer can't keep, before the copy (a zip's were checked)
        windows_names(copied)
    need = total * (1 if staged else 2)  # original/ and source/ (a zip is unpacked already)
    if into is not None:
        own_total, own_copied = _tree(into)
        need += own_total
        if needs_name_check():
            windows_names(own_copied)
    with contextlib.suppress(OSError):
        need += apk.stat().st_size if apk else 0
    if need > shutil.disk_usage(migrations).free - SPARE:
        raise config.ConfigError.keyed("migrate.copy_space", folder=migrations, need=size(need + SPARE, up=True),
                                       free=size(shutil.disk_usage(migrations).free))

    tmp = Migration(staged or migrations / f".{m.name}.setup")
    with contextlib.ExitStack() as held:
        try:
            if not staged:
                try:
                    os.mkdir(tmp.folder, 0o700)
                except FileExistsError:  # another settings folder's migrate took the name this moment
                    sys.exit(f"no free folder name for {m.name} in {migrations}; try again in a minute")
                held.enter_context(setup_lock(tmp.folder))
            lines = _build(tmp, project, apk, bundle, record, staged is not None, into, own_signing, skip_existing)
            if os.name == "nt":
                _before_rename(tmp.folder)
            try:
                files.replace(tmp.folder, m.folder)
            except OSError as e:  # the name was taken meanwhile (by hand, or a setup under another settings folder)
                if not (isinstance(e, (FileExistsError, NotADirectoryError)) or e.errno == errno.ENOTEMPTY):
                    raise  # any other failure says what it is, not "no free name"
                sys.exit(f"no free folder name for {m.name} in {migrations}; try again in a minute")
        except BaseException as e:
            remove(tmp.folder)  # still under its lock: no sweep sees it half deleted
            if _no_space(e):
                raise config.ConfigError.keyed("migrate.copy_space", folder=migrations, need=size(need + SPARE, up=True),
                                               free=size(shutil.disk_usage(migrations).free)) from None
            if isinstance(e, OSError):  # harmonify's own side (read-only, I/O error): the project's are said above
                raise config.unwritable(migrations, e) from None
            raise
        with contextlib.suppress(OSError):  # renamed: the lock file isn't a setup's any more (the lock goes with it)
            (m.data / SETUP_LOCK).unlink()
    with migration_lock(m), log.opened(m):  # the log's one writer: the run lock's holder
        SCAFFOLD.info(f"migration made: {m.folder}, app {record['app']} from {record['project']}, {variant.module} "
                      f"({variant.name}), app ID {record['app_id'] or '?'}, harmonify {record['harmonify']}, "
                      f"original app {apk or 'not given'}")
        for line in lines:
            SCAFFOLD.warning(line)
    return m, record


def _before_rename(folder: Path) -> None:
    """Windows can't rename a folder while a file inside is open, the held setup lock included. Deleted, its file no
    longer counts (the lock stays held); the folder's time is touched, so a sweep meanwhile still takes it for one
    being made (sweep's minute) and leaves it."""
    with contextlib.suppress(FileNotFoundError):  # NTFS frees a deleted name at once (POSIX delete semantics)
        (folder / layout.DATA / SETUP_LOCK).unlink()
    os.utime(folder)


def _own_project(tmp: Migration, into: Path, record: dict[str, object], allow: bool, own_signing: bool,
                 skip_existing: bool) -> list[str]:
    """work/migrated from the customer's own HarmonyOS project instead of the template: copied as the
    original is, the files the AI may not read taken out of the copy (judged on the bytes copied), then
    own_project's edits and its first build. Returns the English log lines of the links it skipped."""
    from harmonify.migration import own_project  # not at import: it imports the finish, which the loop imports

    app = tmp.work / "migrated"
    _copy(into, app)
    for p in [app, *app.rglob("*")]:  # the copy is the AI's to change: a read-only file of theirs stays none
        if not p.is_symlink():
            p.chmod(p.stat().st_mode | stat.S_IWUSR)
    skipped = drop_outside_links(app)
    w = withhold.scan(app, allow_service=allow)  # the user's one answer about service settings files
    # the signing files by the project's own paths: one named by its absolute path is inside the copy too
    out = list(dict.fromkeys([*own_project.signing_files(into, app), *(f.path for f in w.files)]))
    outside = own_project.signing_outside(into, app)  # before prepare() takes the signing settings out of the copy
    for rel in out:
        files.remove_tree(app, rel)
    for path, _ in w.replaced:
        if os.path.lexists(app / path):
            data, _ = withhold.rewrite(path, (app / path).read_bytes())
            (app / path).write_bytes(data)
    run = record.get("run")
    chosen = run.get("bundle") if isinstance(run, dict) else None  # None: no signing profile chosen yet
    theirs = own_project.prepare(tmp.data, app, chosen if isinstance(chosen, str) else None)
    record["format"] = layout.OWN_PROJECT_FORMAT  # older versions would build and reformat it by the template's rules
    if own_signing:  # the sweep of signing files keeps a marked pair: the project's own is never a default
        record["project_signing"] = "own"
    record["into"] = {"project": str(into), "bundle": theirs, "withheld": out[:LISTED],
                      "signing": outside,
                      "replaced": [path for path, _ in w.replaced][:LISTED]}
    if skip_existing:  # before the record is written: a continue reads it from the file
        record["into"]["skip_existing"] = True  # type: ignore[index]
    own_project.first_build(tmp.data, app)
    return [f"skipped a link in the HarmonyOS project: {n} -> {target}" for n, target, _ in skipped]


def _build(tmp: Migration, project: Project, apk: Path | None, bundle: str, record: dict[str, object],
           staged: bool, into: Path | None = None, own_signing: bool = False, skip_existing: bool = False) -> list[str]:
    """Fills the .setup folder; returns the English log lines of the links it skipped and why the build copy has no
    Git history (git_history.clone_history)."""
    work = tmp.work
    if staged:  # the unpacked project is the copy: renamed, never copied twice
        files.replace(project.root, tmp.original)
        remove(tmp.data / "zip")  # files beside the project in the zip
    else:  # migrate says "Copying your project…" around the creation
        _copy(project.root, tmp.original)
    no_history = None if staged else git_history.clone_history(project.root, tmp.history)  # a zip holds no repository
    # the copy as made, before links to outside are dropped: the same lines as the project's own fingerprint, which
    # source/ no longer matches once files are kept out of it
    record["fingerprint"], source_files = fingerprint(tmp.original)
    skipped = drop_outside_links(tmp.original)
    why = {True: "points outside the project", False: "Windows won't let harmonify follow"}
    lines = [f"skipped a link that {why[out]}: {n} -> {target}" for n, target, out in skipped]
    for name, target, out in skipped:
        print(t("migrate.skipped_link" if out else "migrate.skipped_link_unfollowable", name=name, target=target))
    work.mkdir(parents=True)
    if skipped:
        (work / ".harmonify").mkdir()
        (work / ".harmonify/skipped-links.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    answers = record.get("answers")
    allow = isinstance(answers, dict) and answers.get("service_configs") == "allowed"
    w = withhold.scan(tmp.original, allow_service=allow)  # judged on exactly the bytes copied
    record["withheld"] = {"files": [f.path for f in w.files][:LISTED], "count": len(w.files),
                          "replaced": [[path, list(names)] for path, names in w.replaced]}
    lines += derive_source(tmp, w) + ([no_history] if no_history else [])
    read_only(tmp.original)
    if into is not None:
        lines += _own_project(tmp, into, record, allow, own_signing, skip_existing)
    else:
        shutil.copytree(PKG / "templates/harmonyos-app", work / "migrated",
                        ignore=lambda d, n: skip(d, n) | {"build"} & set(n))
        app = work / "migrated/AppScope/app.json5"
        app.write_text(set_bundle(app.read_text(encoding="utf-8"), bundle), encoding="utf-8")
        try:  # the source's files are unknown: one this can't read leaves the template's resources as they are
            with tempfile.TemporaryDirectory(dir=tmp.data) as helper:  # the Mac helpers, gone when the pictures are drawn
                which, drawn = resources.scope(work / "source", record, apk), {}
                trace = sf_symbol.tracer(Path(helper)) if which.ios else None

                def symbols(names: set[str]) -> dict[str, bytes]:
                    drawn.update(trace(names) if trace else {})
                    return drawn

                record["resources"] = resources.pack(
                    work / "source", work / "migrated", which, pdf_image.renderer(Path(helper)) if which.ios else None,
                    symbols=symbols, fresh=True)
                if drawn:  # what the customer is told to replace before publishing, also under another name
                    record["sf_symbols"] = [[n, hashlib.sha256(svg).hexdigest()] for n, svg in sorted(drawn.items())]
        except Exception as e:
            lines.append(f"the source's resources were not converted: {e!r}")
    (work / "screenshots").mkdir()
    write_agent_files(work, source_device="emulator", data=tmp.data, platform=str(record["source_platform"]))  # the record comes last
    tmp.sessions.mkdir(parents=True)
    if record["module"] == "Package.swift" and project.root.name.endswith(".swiftpm"):  # layout.Migration.build_copy
        (tmp.records / layout.OWN_NAME).write_bytes(os.fsencode(project.root.name))
        record["format"] = max(int(str(record["format"])), layout.OWN_NAME_FORMAT)  # an older version would build without it, outside build-copy/<name>
    if apk and record["source_platform"] == "ios":  # run as step 3's build would be: step 3 doesn't build
        from harmonify.ios import given

        given.keep(apk, tmp.data)
    elif apk:  # installed by the run, before its first round (agent_loop._install_original)
        try:
            src = open(apk, "rb")
        except OSError:  # the APK's side, not harmonify's
            raise config.ConfigError.keyed("migrate.copy_unreadable", path=apk) from None
        with src, open(tmp.records / ORIGINAL_APK, "xb", opener=lambda p, fl: os.open(p, fl, 0o600)) as dst:
            shutil.copyfileobj(src, dst)
    # what the start rules name as changed later; ASCII escapes: a file name that isn't UTF-8 round-trips
    files.atomic_write(tmp.records / SOURCE_FILES, json.dumps(source_files, sort_keys=True).encode(), mode=0o600,
                       prefix="source-files-tmp-", suffix=".json")
    layout.write_record(tmp, record)
    return lines


def _drop_links_to_hidden(m: Migration, copy: Path) -> None:
    """A link in build-copy/ leading to a withheld file, or to a folder holding one, removed: the build-fix agent's
    deny rules name the withheld paths, not an alias to them (on Windows its reads follow a link)."""
    from harmonify.migration import build_fix  # imports this module

    def key(rel: str) -> str:
        return "" if rel == "." else "/".join(map(host.fold, rel.split("/")))

    def under(a: str, b: str) -> bool:
        return not b or a == b or a.startswith(b + "/")

    hidden = [key(h) for h in build_fix.hidden(m)]
    real = os.path.realpath(copy)
    for link in [p for p in copy.rglob("*") if p.is_symlink()]:
        to = key(Path(os.path.relpath(os.path.realpath(link), real)).as_posix())
        if any(under(to, h) or under(h, to) for h in hidden):
            SCAFFOLD.info(f"build copy: skipped the link {ascii(link.relative_to(copy).as_posix())[1:-1]} to a "
                          "withheld file")
            link.unlink()


BUILD_MARK = ".harmonify-complete"  # written last in build-copy/: a copy without it is half made

def build_copy(m: Migration, *, fresh: bool = False) -> Path:
    """build-copy/, what the original's build uses: original/ with the withheld files kept (the build needs them),
    writable, links out of it and junctions skipped (CocoaPods' header links inside stay). A complete copy (BUILD_MARK)
    is reused with the build-fix agent's changes; `fresh` deletes it and harmonify-data/android-build first. The
    caller holds the run lock and checked the free space."""
    copy = m.build_copy
    files.check(m.data)  # under a run, the pinned harmonify-data/: Replaced, nothing deleted or copied
    data = m.data.relative_to(m.folder).as_posix()  # deleted from the migration folder down: no folder above followed
    if fresh:
        for name in ("build-copy", "android-build"):
            files.remove_tree(m.folder, f"{data}/{name}")
    if os.path.isfile(copy / BUILD_MARK) and not os.path.islink(copy):
        git_history.restore_agent_git(m)  # a killed build's link gone, the agent's own repository back: no session finds ours
        return copy
    files.remove_tree(m.folder, f"{data}/build-copy")
    files.remove_tree(m.folder, f"{data}/{git_history.AGENT_GIT}")  # the agent's .git in the copy deleted: gone with it
    files.unpin(m.data / git_history.PRIVATE)
    files.remove_tree(m.folder, f"{data}/{git_history.PRIVATE}")  # an earlier copy's build .git folders

    try:
        shutil.copytree(m.original, copy, ignore=_ignore, symlinks=True, copy_function=_copy_file)
    except _Unreadable as e:
        raise _refused(e.args[0], e.__cause__) from None
    finally:  # a half copy too: the next build_copy deletes it
        _unflag(copy)
    for top, dirs, names in os.walk(copy):  # original/ is read-only; the build writes into its copy
        for n in [*dirs, *names]:
            p = os.path.join(top, n)
            if not os.path.islink(p):
                os.chmod(p, os.lstat(p).st_mode | stat.S_IWUSR)
    os.chmod(copy, os.lstat(copy).st_mode | stat.S_IWUSR)
    for name, target, _ in drop_outside_links(copy):  # judged where it now leads: a climb out of the copy too
        SCAFFOLD.info(f"build copy: skipped the link {name} -> {target}")
    _drop_links_to_hidden(m, copy)
    git_history.link_history(m)
    files.atomic_write(copy / BUILD_MARK, b"", mode=0o600, prefix=".harmonify-complete-")
    return copy
