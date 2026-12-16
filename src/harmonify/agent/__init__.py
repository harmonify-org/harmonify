"""What both agent tools (hmfy, harmonify-build) share. Standard library only: the tools import it first."""

from __future__ import annotations

import os
import stat
from pathlib import Path


def stream(path: str) -> bool:
    """Windows: a `:` after the drive letter names an NTFS stream (`x::$DATA` is the file `x`), which a check on
    the path's name would miss."""
    return os.name == "nt" and ":" in path[2:]


def safe_text(p: Path, limit: int) -> str | None:
    """A regular file's text, opened without following a link or blocking, a UTF-8 BOM dropped (Windows
    PowerShell 5.1 writes one); None for anything else, binary or bigger than `limit` bytes."""
    if os.path.islink(p):  # Windows has no O_NOFOLLOW
        return None
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        data = f.read(limit + 1)
    return None if b"\0" in data[:8192] else data.decode("utf-8-sig", "replace")


TREE_LINES = 600  # hmfy ui's, src-ui's and src-settings' longest output
TAIL_LINES = 100  # the last lines stay when the middle is cut (ui prints the app's window last)


def capped(lines: list[str], more: str = "more lines", keep: int = TREE_LINES, tail: int = TAIL_LINES) -> str:
    """At most `keep` lines, cut from the middle (usually a long list), with a line saying how many it left out, so
    what's missing isn't taken as missing from the screen or the files. The last `tail` lines stay."""
    cut = len(lines) - keep
    if cut <= 0:
        return "\n".join(lines)
    head = keep - tail
    return "\n".join([*lines[:head], f"... {cut} {more}", *lines[head + cut:]])
