"""What harmonify uninstall deletes and what it keeps: only folders carrying harmonify's marker, never one holding a
migration, never a `root` container recursively; copying the signing files out, verified; and the command link and
PATH lines the installer added on Linux and macOS."""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from harmonify import config
from harmonify.system import files

RC_LINE = 'export PATH="$HOME/.local/bin:$PATH"  # added by harmonify'  # install.sh appends exactly this line
DELETABLE = ("settings", "tools", "program", "signing", "temp")  # deleted recursively; root never
DEEP = 4  # levels searched for a migration's record before a folder is deleted
RECORD = Path("harmonify-data/records/migration.json")


@dataclass
class Folder:
    path: Path
    kind: str | None  # its marker's kind, None without one
    why: str = ""  # set when kept: the uninstall.why.* key
    children: list[Folder] = field(default_factory=list)  # a root container's marked children


def _real(p: Path) -> Path:
    """`p` resolved, as this computer compares names (host.fold): only for comparing, never for a path to use."""
    from harmonify.system import host

    return Path(host.fold(os.path.realpath(p)))


def _dirs(top: Path, depth: int):
    """`top` and the folders under it down to `depth` levels, never entering a link or a junction."""
    level = [top]
    for _ in range(depth + 1):
        nxt = []
        for d in level:
            yield d
            with contextlib.suppress(OSError), os.scandir(d) as it:
                nxt += [Path(e.path) for e in it if e.is_dir(follow_symlinks=False) and not e.is_junction()]
        level = nxt


def holds_migration(folder: Path, protected: list[Path]) -> bool:
    """Whether deleting `folder` would delete a migration or the home folder: one of `protected` (indexed migrations,
    the migrations folder, the home folder, folders kept already) is it or inside it, or a migration's record lies up
    to DEEP levels down (an old migrations folder no longer in the index is still the user's work)."""
    f = _real(folder)
    if any(f == (r := _real(p)) or f in r.parents for p in protected):
        return True
    return any((d / RECORD).is_file() for d in _dirs(folder, DEEP))


def size(folder: Path) -> int:
    total = 0
    for d in _dirs(folder, 10**6):
        with contextlib.suppress(OSError), os.scandir(d) as it:
            total += sum(e.stat(follow_symlinks=False).st_size for e in it if not e.is_dir(follow_symlinks=False))
    return total


def folder(path: Path) -> Folder | None:
    """`path` as uninstall sees it; None when there is nothing there."""
    if not os.path.lexists(path):
        return None
    if files.is_link(path) or not path.is_dir():
        return Folder(path, None, "uninstall.why.not_marked")
    kind = files.marked(path)
    found = Folder(path, kind, "" if kind in DELETABLE or kind == "root" else "uninstall.why.not_marked")
    if kind == "root":
        with contextlib.suppress(OSError), os.scandir(path) as it:
            found.children = sorted((f for e in it if e.is_dir(follow_symlinks=False) and not e.is_junction()
                                     and (f := folder(Path(e.path))) is not None and f.kind in DELETABLE),
                                    key=lambda f: f.kind == "settings")  # the settings folder last
    return found


def gather(paths: list[Path]) -> list[Folder]:
    """harmonify's folders among `paths` and their marked parents (a root container), each once, in delete order:
    the settings folder after the others (it holds the shared lock and the password ledger), a container after its
    children, and harmonify itself last, so a run stopped on the way can still be finished by harmonify."""
    found: dict[Path, Folder] = {}
    for p in paths:
        for q in (p, p.parent):
            if (f := folder(q)) is not None and (q == p or f.kind == "root"):
                found.setdefault(_real(q), f)
    inside = {_real(c.path) for f in found.values() for c in f.children}
    order = {"settings": 2, "root": 3, "program": 4}
    return sorted((f for k, f in found.items() if k not in inside), key=lambda f: order.get(f.kind or "", 1))


def delete(f: Folder, protected: list[Path]) -> list[Folder]:
    """Deletes `f` when it may be (marked deletable, a real folder, holding no migration); the folders kept, each
    with why. A container loses its marked children, then goes only when nothing else is left in it."""
    if f.why:
        return [f]
    if f.kind == "root":
        kept = [k for c in f.children for k in delete(c, protected)]
        try:
            left = [e for e in os.listdir(f.path) if e != files.MARKER]
        except OSError:
            left = ["?"]
        if left:
            f.why = "uninstall.why.migrations" if holds_migration(f.path, protected) else "uninstall.why.other_files"
            return [*kept, f]
        (f.path / files.MARKER).unlink(missing_ok=True)
        os.rmdir(f.path)  # never recursive: empty but for the marker
        return kept
    if holds_migration(f.path, protected):
        f.why = "uninstall.why.migrations"
        return [f]
    try:  # the marker goes last: a delete stopped on the way leaves a folder a second run still knows as harmonify's
        with os.scandir(f.path) as it:
            names = [e.name for e in it if e.name != files.MARKER]
        for name in names:
            files.remove_tree(f.path, name)  # never follows a link or junction inside
        (f.path / files.MARKER).unlink(missing_ok=True)
        os.rmdir(f.path)
    except OSError:
        f.why = "uninstall.why.other_files"
        return [f]
    return []


def _copy(src: Path, dst: Path) -> None:
    data = src.read_bytes()
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def inside_any(p: Path, folders: list[Path]) -> bool:
    """`p` is one of `folders` or inside one (resolved: a link into one counts)."""
    r = _real(p)
    return any(r == (f := _real(q)) or f in r.parents for q in folders)


def save_signing(saved: list[tuple[Path, str]], base: Path) -> Path:
    """Copies each signing file to a new folder `base` (or `base`-2, -3, ... when taken) and checks each copy's size
    and SHA-256 against the original; raises OSError naming what failed. Only files: passwords are never written."""
    dest, n = base, 1
    base.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            dest.mkdir(mode=0o700)
            break
        except FileExistsError:
            n += 1
            dest = base.with_name(f"{base.name}-{n}")
    for src, name in saved:
        _copy(src, dest / name)
        want, got = src.read_bytes(), (dest / name).read_bytes()
        if len(got) != len(want) or hashlib.sha256(got).digest() != hashlib.sha256(want).digest():
            raise OSError(f"the copy of {name} differs from the original")
    return dest


def remove_rc_lines(home: Path) -> list[Path]:
    """Takes harmonify's exact PATH line out of the shell files the installer may have added it to; each file is
    rewritten atomically with its mode, other lines untouched. Returns the linked rc files (a dotfile manager's) that
    hold the line: never rewritten through the link, so the user is told."""
    rcs = {home / ".profile", home / ".bashrc", home / ".bash_profile", home / ".bash_login",  # the last two: macOS bash
           home / ".zshrc"}
    if zdot := os.environ.get("ZDOTDIR"):
        rcs.add(Path(zdot) / ".zshrc")
    linked = []
    for rc in sorted(rcs):
        try:
            st = os.stat(rc, follow_symlinks=False)
            lines = rc.read_bytes().decode("utf-8", "surrogateescape").splitlines(keepends=True)
        except OSError:
            continue
        kept = [line for line in lines if line.rstrip("\r\n") != RC_LINE]
        if kept == lines:
            continue
        if not stat.S_ISREG(st.st_mode):
            linked.append(rc)
            continue
        files.atomic_write(rc, "".join(kept).encode("utf-8", "surrogateescape"), mode=stat.S_IMODE(st.st_mode),
                           prefix=f".{rc.name}-harmonify-")
    return linked


def remove_link(home: Path, program: Path) -> None:
    """Deletes ~/.local/bin/harmonify when it is the installer's link into `program`."""
    link = home / ".local/bin/harmonify"
    with contextlib.suppress(OSError):
        if link.is_symlink() and Path(os.readlink(link)).parent.parent == program:
            link.unlink()


def stop_started(*tools: Path) -> None:
    """Ends what harmonify started: leftover run units of this settings folder (its emulator included) and an adb or
    hdc server whose program lies in one of the tool folders `tools` (the current one and those the tools were left
    in), stopped with that program; others' servers are left alone."""
    from harmonify.devices import servers
    from harmonify.system import processes

    if config.config_path().is_dir():  # no settings folder, no namespace: and none is made here
        processes.sweep_namespace()
    for folder in tools:
        servers.stop_own(folder)


def system_changes() -> list[dict[str, object]]:
    try:
        return config.system_changes()
    except config.ConfigError:
        return []
