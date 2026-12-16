"""What the tool folder holds and what uses it: `clean` deletes what nothing needs, `move` carries it to a new
place. Nothing is changed until the user says yes."""

from __future__ import annotations

import contextlib
import os
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from harmonify import config, toolchain
from harmonify.devices import servers
from harmonify.migration import index
from harmonify.migration.index import View
from harmonify.migration.layout import Migration
from harmonify.messages import t
from harmonify.system import disk, files, host

VERSIONED = (toolchain.JAVA, toolchain.HARMONYOS, toolchain.GIT)  # <kind>/<version>/ folders
SDK = toolchain.ANDROID_SDK  # Google's layout: one folder per package, at any depth
KINDS = (*VERSIONED, SDK)  # the folders a recorded tool sits in (see _place)
BUILD_HOME = toolchain.BUILD_HOME
GRADLE_ORIGINAL = toolchain.GRADLE_ORIGINAL  # never its android/ (the debug key) nor init.d
OLD = 3600  # seconds: a younger leftover may still belong to a running install
DEPTH = 4  # levels searched for a migration record before a folder is deleted
LEFT_IN_PLACE = "tools_dir_old"  # in config.json, not a setting: tool folders the user left behind, shown by cache


@dataclass
class Row:
    kind: str  # java, harmonyos, git, android-sdk, gradle, build, leftovers
    name: str  # the version folder or SDK package path ("" for the fixed rows)
    version: str  # "" for the fixed rows
    sizes: dict[Path, int] = field(default_factory=dict)  # what clean deletes for it, each with its size
    partial: bool = False  # a folder couldn't be read whole: at least `size`
    default: str = ""  # harmonify's own: "java" (the Java the HarmonyOS tools use) or "other"
    held: bool = False  # a link, or holding a migration record: never deleted (see _safe)
    users: list[View] = field(default_factory=list)  # unfinished migrations using it

    @property
    def size(self) -> int:
        return sum(self.sizes.values())

    @property
    def shared(self) -> bool:
        """Every migration refills it."""
        return self.kind in ("gradle", "build")

    @property
    def freeable(self) -> bool:
        """Never deleted: harmonify's defaults, what an unfinished migration uses, the Huawei tools."""
        return not (self.default or self.users or self.held or self.kind == "harmonyos")


def usage(path: Path) -> tuple[int, bool]:
    """Bytes on disk under `path` (st_blocks where the OS has them: what deleting frees), never following a link or
    junction, each file once (Gradle's caches hard-link); False when a part couldn't be read."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return 0, True
    except OSError:
        return 0, False
    seen: set[tuple[int, int]] = set()

    def size(s: os.stat_result, inode: int) -> int:
        # scandir's stat has no st_dev or st_ino on Windows (0): the walk stays on the volume of `path` there (a
        # junction or a mounted folder is never entered) and DirEntry.inode() asks Windows for the file's own number
        if (key := (s.st_dev or st.st_dev, s.st_ino or inode)) in seen:
            return 0
        seen.add(key)
        blocks = getattr(s, "st_blocks", None)
        return blocks * 512 if blocks is not None else s.st_size

    total, whole = size(st, st.st_ino), True
    stack = [str(path)] if os.path.isdir(path) and not files.is_link(path) else []
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        total += size(e.stat(follow_symlinks=False), e.inode())
                        if e.is_dir(follow_symlinks=False) and not e.is_junction():
                            stack.append(e.path)
                    except OSError:
                        whole = False
        except OSError:
            whole = False
    return total, whole


def _place(p: str | Path) -> tuple[str, ...] | None:
    """Where a tool sits inside a tool folder (java/temurin-21…): from its last kind folder on, so a tool folder that
    moved (or is reached through a link) still names the same item."""
    parts = Path(os.path.normpath(p)).parts
    at = max((i for i, part in enumerate(parts) if part in KINDS), default=None)
    return None if at is None else parts[at:]


def used() -> dict[tuple[str, ...], list[View]]:
    """The tools each unfinished migration uses, by place: its record's run.tools through the index, so a missing or
    unplugged migration counts too."""
    out: dict[tuple[str, ...], list[View]] = {}
    for v in index.views():
        if index.finished(v):
            continue
        for p in v.entry.tools:
            if (key := _place(p)) is not None:
                out.setdefault(key, []).append(v)
    return out


def _defaults() -> dict[tuple[str, ...], str]:
    """harmonify's defaults by place: the Java the HarmonyOS tools use, the HarmonyOS tools, its own Git, and its own
    adb, emulator and system image."""
    from harmonify.system import git
    from harmonify.toolchain import android_sdk

    out = {(SDK, *p.split(";")): "other" for p in (android_sdk.PACKAGE_ADB, *android_sdk.PACKAGES_EMULATOR)}
    for kind, find in (("java", config.java_home), ("other", config.harmonyos_tools_dir), ("other", git.bash)):
        try:
            found = find()
        except config.ConfigError:  # none set or found: doctor says why
            continue
        if found is not None and (key := _place(found)) is not None:
            out[key] = kind
    return out


def _children(folder: Path) -> list[Path]:
    """The real folders in `folder` (never a link), hidden ones (lock files, a .setup-*) left out."""
    try:
        with os.scandir(folder) as it:
            return sorted(Path(e.path) for e in it if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)
                          and not e.is_junction())
    except OSError:
        return []


def _packages(sdk: Path, below: tuple[str, ...] = (), depth: int = 4) -> list[tuple[str, ...]]:
    """The packages in harmonify's own Android SDK: folders holding the `.complete` marker, at most `depth` down."""
    out = []
    for p in _children(sdk.joinpath(*below)):
        here = (*below, p.name)
        if (p / toolchain.COMPLETE).is_file():
            out.append(here)
        elif depth > 1:
            out += _packages(sdk, here, depth - 1)
    return out


def _version(kind: str, folder: Path, root: Path) -> str:
    from harmonify.toolchain import android_sdk, java

    if kind == "java":
        return java.version(folder) or folder.name
    if kind == SDK:
        return android_sdk.revision(root / SDK, ";".join(folder.relative_to(root / SDK).parts))
    return folder.name


def _leftovers(root: Path) -> list[Path]:
    """What a killed install left (toolchain.sweep's): `.setup-*` folders and what is in `.downloads`, older than
    OLD."""
    found = []
    for folder, keep in ((root, lambda n: n.startswith(".setup-")), (root / toolchain.DOWNLOADS, lambda n: True)):
        with contextlib.suppress(OSError):
            found += [Path(e.path) for e in os.scandir(folder) if keep(e.name)]
    now = time.time()
    out = []
    for p in found:
        with contextlib.suppress(OSError):
            if now - os.lstat(p).st_mtime >= OLD:
                out.append(p)
    return out


def _fixed(root: Path) -> list[Row]:
    from harmonify.toolchain import huawei

    build = root / BUILD_HOME
    keep = {huawei.WARM_LOCK, files.MARKER}  # a lock file is never deleted: unlinking it races a waiter
    shared = {
        "gradle": [root / GRADLE_ORIGINAL / "caches", root / GRADLE_ORIGINAL / "wrapper", root / toolchain.GRADLE_BOXED / "caches"],
        # the warm marker first: a clean stopped halfway never leaves a "warmed" build home behind (huawei.warmed)
        "build": sorted((build / n for n in os.listdir(build) if n not in keep), key=lambda p: p.name != huawei.MARKER)
        if build.is_dir() else [],
        "leftovers": _leftovers(root),
    }
    rows = [Row(kind, "", "", {p: 0 for p in paths if os.path.lexists(p)}) for kind, paths in shared.items()]
    return [r for r in rows if r.sizes]


def inventory(measure: bool = True) -> list[Row] | None:
    """Every item in the tool folder with what uses it (and its size, with `measure`); None when there is no tool
    folder yet. Unknown folders are left out: never listed, never deleted."""
    root = toolchain.tools_dir()
    if not root.is_dir():
        return None
    rows = [Row(kind, p.name, "", {p: 0}) for kind in VERSIONED for p in _children(root / kind)]
    rows += [Row(SDK, "/".join(pkg), "", {root.joinpath(SDK, *pkg): 0}) for pkg in _packages(root / SDK)]
    defaults, users = _defaults(), used()
    for r in rows:
        folder = next(iter(r.sizes))
        here = (r.kind, *Path(r.name).parts)
        r.version = _version(r.kind, folder, root)
        r.default = next((v for k, v in defaults.items() if k[:len(here)] == here), "")
        r.users = [v for k, vs in users.items() if k[:len(here)] == here for v in vs]
    for r in rows:
        r.held = r.freeable and not _safe(root, next(iter(r.sizes)))
    for r in (fixed := _fixed(root)):  # a link or a record in a shared cache: that part is left out
        r.sizes = {p: 0 for p in r.sizes if _safe(root, p)}
    rows += [r for r in fixed if r.sizes]
    if measure:
        for r in rows:
            for p in r.sizes:
                r.sizes[p], whole = usage(p)
                r.partial |= not whole
    return rows


def left_in_place(emptied: bool = False) -> list[Path]:
    """Earlier tool folders the user chose to leave behind that still hold some of harmonify's items; with `emptied`,
    those that hold nothing at all any more (uninstall still removes the marked folder itself; one holding the user's
    own files stays)."""
    try:
        raw = config._load(config.config_file()).get(LEFT_IN_PLACE)
    except config.ConfigError:
        return []
    return [Path(p) for p in raw if isinstance(p, str) and (own(Path(p)) or (emptied and not contents(Path(p))))] if isinstance(raw, list) else []


def _take(stack: contextlib.ExitStack, path: Path, what: str) -> None:
    """Holds `path`'s lock without waiting; lock.busy naming the holder otherwise."""
    from harmonify.agent.hmfy import locks

    try:
        stack.enter_context(locks.lock(path, what, wait=0))
    except SystemExit as e:  # BUSY: another harmonify installs, builds or warms up with this tool folder
        if isinstance(e, config.ConfigError):
            raise
        holder = path.read_text(encoding="utf-8", errors="replace").strip() or path.name
        raise config.ConfigError.keyed("lock.busy", holder=holder) from None


@contextlib.contextmanager
def _quiet(root: Path, what: str, warm: bool = True) -> Iterator[None]:
    """No install (from any settings folder sharing the tool folder: its install lock), build or (with `warm`)
    warm-up runs while the tool folder changes. The caller holds the shared lock. The build lock and the migrations
    in use are this settings folder's only: two settings folders sharing one tool folder is unsupported."""
    from harmonify.system import processes
    from harmonify.toolchain import huawei, hvigor

    processes.sweep_namespace()  # a killed run's leftover units (an emulator writing its AVD) end first
    with contextlib.ExitStack() as stack:
        _take(stack, Path(os.path.realpath(root)) / toolchain.INSTALL_LOCK, what)  # resolved: as toolchain.sweep
        _take(stack, hvigor.build_lock(), what)
        if warm and (root / BUILD_HOME).is_dir():
            _take(stack, root / BUILD_HOME / huawei.WARM_LOCK, what)
        yield


def _holds_record(folder: Path) -> bool:
    """A migration record within DEPTH levels below `folder` (links and junctions not entered); a folder that can't
    be read counts as holding one."""
    level = [str(folder)]
    for _ in range(DEPTH + 1):
        below = []
        for d in level:
            if os.path.lexists(Migration(Path(d)).record_file):
                return True
            try:
                with os.scandir(d) as it:
                    below += [e.path for e in it if e.is_dir(follow_symlinks=False) and not e.is_junction()]
            except NotADirectoryError:
                continue
            except OSError:
                return True
        level = below
    return False


def _safe(root: Path, p: Path) -> bool:
    """`p` may be deleted: it lies inside the tool folder `root` (resolved: the tool folder itself may be a link), is
    no link or junction (nor any folder on the way) and holds no migration record."""
    real = Path(os.path.realpath(root))
    rel = p.relative_to(root)
    target = real / rel
    return bool(rel.parts) and ".." not in rel.parts and not files.is_link(target) and \
        host.fold(os.path.realpath(target)) == host.fold(target) and not _holds_record(target)


def _delete(root: Path, p: Path) -> bool:
    """Deletes `p` when _safe says so, checked again right before; whether it was deleted."""
    if not _safe(root, p):
        return False
    files.remove_tree(Path(os.path.realpath(root)), str(p.relative_to(root)))
    return True


def clean(shown: list[Row]) -> tuple[int, list[tuple[Path, str]]]:
    """Deletes what `shown` (the plan the user said yes to) lists and the plan, made again under the locks, still
    holds: each item on its own, so an interrupted clean is safe to repeat. The bytes freed and what failed, with
    why. The caller holds the shared lock."""
    root = toolchain.tools_dir()
    freed, failed = 0, []
    with _quiet(root, "cleaning the tool folder"):
        still = {p for r in inventory(measure=False) or [] if r.freeable for p in r.sizes}
        for r in shown:
            for p, n in r.sizes.items():
                if p not in still:
                    continue
                try:
                    if _delete(root, p):
                        freed += n
                except OSError as e:  # a file another program holds (Windows): named, the clean goes on
                    failed.append((p, e.strerror or str(e)))
    return freed, failed


def contents(folder: Path) -> list[str]:
    """What a folder holds besides harmonify's marker and its install lock."""
    try:
        return sorted(n for n in os.listdir(folder) if n not in (files.MARKER, toolchain.INSTALL_LOCK))
    except OSError:
        return []


def own(folder: Path) -> list[str]:
    """What harmonify wrote in the tool folder `folder` (toolchain.OWN), the only names a move carries: the user's own
    files there, and anything holding a migration record, stay where they are."""
    return [n for n in toolchain.OWN if os.path.lexists(folder / n) and not _holds_record(folder / n)]


def _no_junctions(folder: str, names: list[str]) -> set[str]:
    return {n for n in names if os.path.isjunction(os.path.join(folder, n))}  # never copies what lies outside


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir() and not files.is_link(src):
        shutil.copytree(src, dst, symlinks=True, ignore=_no_junctions)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def move(old: Path, new: Path, value: str) -> list[tuple[Path, str]]:
    """Moves harmonify's own items (`own`) from the tool folder `old` to `new` and saves `value` as tools_dir ("" = the
    default); what couldn't be deleted from the old folder afterwards, with why. `new` must be missing or empty (and
    not inside `old`); a missing one is made with harmonify's marker, an existing one never gets it. On one disk each
    item is renamed; across disks everything is copied, the setting saved, then the old copies deleted, so a kill
    leaves both copies and the setting unchanged. A failure before the setting is saved puts everything back. The
    caller holds the shared lock."""
    # empty: harmonify's own marker and install lock don't count (a tool folder the tools left before, moved back to)
    if new.is_relative_to(old) or (new.exists() and (not new.is_dir() or contents(new))):
        raise config.ConfigError.keyed("cache.move_not_empty", folder=new)
    # no warm-up lock: its file moves with build-home (Windows renames no folder with an open file in it); a warm-up
    # runs only inside a migrate, which the shared lock keeps out
    with _quiet(old, "moving the tool folder", warm=False):
        failed = _drop_setups(old)
        names = own(old)
        across = disk.device(old) != disk.device(new)
        if across:
            size = sum(usage(old / n)[0] for n in names) + toolchain.SPARE
            if (free := shutil.disk_usage(host.existing(new)).free) < size:
                raise config.ConfigError.keyed("download.space", what=t("cache.move_what"),
                                               need=toolchain.size(size, up=True), folder=new,
                                               free=toolchain.size(free))
        servers.stop_own(old)  # harmonify's own hdc and adb, started from here and left running
        made = not new.exists()
        config.private_dir(new, "tools" if made else None, own=made)
        done: list[str] = []
        try:
            _save(None, left=new)  # a move killed halfway: cache names the new folder (uninstall deletes it if ours)
            for n in names:
                if across:
                    done.append(n)  # first: a half-made copy goes too
                    _copy(old / n, new / n)
                else:
                    files.replace(old / n, new / n)
                    done.append(n)
            _save(value, moved=(old, new, names), left=old)  # shown as not in use only while some of it stays
        except BaseException as e:
            for n in done:
                with contextlib.suppress(OSError):
                    files.remove_tree(Path(os.path.realpath(new)), n) if across else files.replace(new / n, old / n)
            if made and not contents(new):
                with contextlib.suppress(OSError):
                    files.remove_tree(new)
            if isinstance(e, OSError):  # a full disk, a file in use: said, never a traceback; nothing changed
                raise config.ConfigError.keyed("cache.move_failed", folder=new, error=e.strerror or e) from None
            raise
        for n in names if across else ():
            try:
                files.remove_tree(Path(os.path.realpath(old)), n)
            except OSError as e:
                failed.append((old / n, e.strerror or str(e)))
        return failed


def _drop_setups(old: Path) -> list[tuple[Path, str]]:
    """Deletes the `.setup-*` folders killed installs left in `old` (the caller holds its install lock exclusively, so
    none is alive): a move doesn't carry them, and nothing would see them in the folder left behind. What couldn't
    be deleted, with why."""
    failed = []
    with contextlib.suppress(OSError):
        for name in [n for n in os.listdir(old) if n.startswith(".setup-")]:
            try:
                files.remove_tree(Path(os.path.realpath(old)), name)  # a link is removed itself, never followed
            except OSError as e:
                failed.append((old / name, e.strerror or str(e)))
    return failed


def _save(value: str | None, *, moved: tuple[Path, Path, list[str]] | None = None, left: Path | None = None) -> None:
    """Saves tools_dir = `value` ("" = the default, None: unchanged). `moved` (old, new, the names moved): settings
    naming a folder inside one of the moved items (a java_home in java/) follow it; one naming the user's own folder
    that stayed (a JDK of theirs beside it) is left alone. `left`: a folder remembered for cache (shown while it holds
    some of harmonify's items). The current folder is never remembered as left behind."""

    def change(data: dict[str, object]) -> None:
        if value:
            data["tools_dir"] = value
        elif value is not None:
            data.pop("tools_dir", None)
        if moved is not None:
            old, new, names = moved
            for key, s in config.SETTINGS.items():
                v = data.get(key)
                if s.path and key != "tools_dir" and isinstance(v, str) and Path(v).is_relative_to(old) and \
                        Path(v).relative_to(old).parts[:1] and Path(v).relative_to(old).parts[0] in names:
                    data[key] = str(new / Path(v).relative_to(old))
        raw = data.get(LEFT_IN_PLACE)
        kept = [p for p in raw if isinstance(p, str)] if isinstance(raw, list) else []
        tools = data.get("tools_dir")
        current = tools if isinstance(tools, str) and tools else str(config.default_tools_dir())
        kept = [p for p in dict.fromkeys([*kept, *([str(left)] if left else [])]) if p != current]
        if kept:
            data[LEFT_IN_PLACE] = kept
        else:
            data.pop(LEFT_IN_PLACE, None)

    config.update(change)


def leave(old: Path | None, value: str) -> None:
    """Saves tools_dir = `value` without moving anything; `old`: the folder left holding something, which cache shows
    as not in use."""
    config.set_value("tools_dir", value) if value else config.reset("tools_dir")  # refused while a migration runs
    _save(value, left=old)
