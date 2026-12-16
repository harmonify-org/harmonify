"""Tuist projects: the customer's tuist generates their Xcode workspace and their dependencies' projects into
Tuist/.build (with links into tuist's own cache). That folder is this computer's state, never copied: the build makes
it again in build-copy/ with the customer's tuist."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from harmonify.ios import mise
from harmonify.system import files

INPUTS = ("Tuist/Package.swift", "Tuist/Package.resolved")  # what `tuist install` installs from


def is_tuist(root: Path) -> bool:
    return (root / "Tuist/Package.swift").is_file() and any(
        (root / name).is_file() for name in ("Project.swift", "Workspace.swift"))


def inputs(copy: Path, folder: str) -> str:
    """A hash of what `tuist install` installs from, read beneath `copy` (code the agent may have written)."""
    h = hashlib.sha256()
    for name in INPUTS:
        h.update(hashlib.sha256(files.read_beneath(copy, Path(folder, name), 16 << 20) or b"").digest())
    return h.hexdigest()


def installed(copy: Path, folder: str) -> bool:
    """Whether `folder`'s Tuist/.build is there beneath `copy`, never through a link (an AI may have deleted it)."""
    try:
        os.close(files.open_beneath(copy, Path(folder, "Tuist/.build"), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)))
    except OSError:
        return False
    return True


def program(source: str, mise_program: str | None) -> str | None:
    """The tuist the customer builds `source` (the app's own folder in their project) with: the one `mise_program`
    picks there (mise trusts only that folder, never harmonify's copies), else the one on PATH. A mise shim is a link
    to mise itself, never tuist."""
    if mise_program and (found := mise.which(mise_program, source, "tuist")):
        return found
    found = shutil.which("tuist")
    return found if found and os.path.basename(found := os.path.realpath(found)) == "tuist" else None
