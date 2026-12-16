"""Free space on the disks a migration writes to, and the sizes of folders that could be removed for room."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from pathlib import Path

from harmonify.system import files, host

NEED = 5 * 10**9  # bytes: a migration's floor, fixed, not a setting


def device(path: Path) -> int | None:
    """The disk holding `path` (or its nearest existing folder); None when it can't be looked at. On Windows the
    volume serial."""
    try:
        return os.stat(host.existing(path)).st_dev
    except OSError:
        return None


def low(paths: Iterable[Path], need: int = NEED) -> list[tuple[Path, int]]:
    """The paths (the first one per disk) whose disk has less than `need` bytes free, with the free bytes. A path
    that can't be measured counts as fine: doctor and the writes themselves report it."""
    seen, out = set(), []
    for p in paths:
        if (dev := device(p)) is None or dev in seen:
            continue
        seen.add(dev)
        try:
            free = shutil.disk_usage(host.existing(p)).free
        except OSError:
            continue
        if free < need:
            out.append((p, free))
    return out


def sizes(folders: Iterable[Path]) -> list[tuple[Path, int]]:
    """Each folder's size on disk, largest first, from an lstat walk that never follows a link. A folder that is
    missing or can't be read is left out; an entry that can't be read counts nothing."""
    out = []
    for folder in folders:
        if not folder.is_dir() or files.is_link(folder):
            continue
        total = 0
        for top, dirs, names in os.walk(folder):  # followlinks=False: a link to a folder is counted, not entered
            for name in dirs + names:
                try:
                    st = os.lstat(os.path.join(top, name))
                except OSError:
                    continue
                blocks = getattr(st, "st_blocks", None)  # what removing it frees; Windows has only the size
                total += blocks * 512 if blocks is not None else st.st_size
            dirs[:] = [d for d in dirs if not files.is_link(os.path.join(top, d))]  # os.walk enters a junction
        out.append((folder, total))
    return sorted(out, key=lambda x: -x[1])
