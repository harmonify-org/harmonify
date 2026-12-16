"""mise, the customer's tool manager: it pins an iOS project's tools (tuist, swiftlint) in a .mise.toml, picks them by
the folder it runs in and the folders above, and runs them only where the customer trusted that config. harmonify's
copies are other folders, so it asks mise in the app's own folder and carries that trust over to the copied config
files alone (a folder in MISE_TRUSTED_CONFIG_PATHS would trust every config below it too)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from harmonify.system import files
from harmonify.system.box import macos

PLACES = ("mise", "~/.local/bin/mise")  # on PATH, else where mise's installer puts it
# shortcut: run on 2026.12.0 only; from 2026.8.9 mise's source has what trusted_copies needs (safe mode, --no-env,
# version files that can be turned off, .monorepo markers), and a later release is taken to keep them
TRUST_FROM = (2026, 8, 9)
# Even --version runs mise's startup migrations. None of the probes may write, and a stale monorepo
# marker must never supply inherited approval that a normal mise load could revoke.
READ_ONLY = """(version 1)
(deny default)
(allow file-read* file-map-executable process-exec* process-fork sysctl-read)
(deny file-read* (regex #"[.]monorepo$"))
"""


def program() -> str | None:
    """mise's own file, through its links."""
    found = next((p for name in PLACES if (p := shutil.which(os.path.expanduser(name)))), None)
    return os.path.realpath(found) if found else None


def _run(argv: list[str], source: str, env: dict[str, str] | None = None) -> str | None:
    """Output of a successful mise query in the requested folder."""
    if not source or not os.path.isdir(source):
        return None
    try:
        r = subprocess.run(argv, cwd=source, stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", timeout=60, env=env)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def which(mise: str, source: str, tool: str) -> str | None:
    path = (_run([mise, "which", tool], source) or "").strip()
    return path if path and os.path.isfile(path) else None


def trusted_copies(mise: str, source: str, folder: Path, copy: Path, env: dict[str, str]) -> list[str]:
    """Carry config approval into the copy only when read-only discovery and trust status agree."""
    if not source:
        return []
    probe = [macos.EXEC, "-p", READ_ONLY, mise]
    version = (_run([*probe, "--version"], os.path.dirname(mise), env) or "").split()
    release = re.fullmatch(r"(\d{1,9})\.(\d{1,9})\.(\d{1,9})", version[0] if version else "")
    if release is None or tuple(map(int, release.groups())) < TRUST_FROM:
        return []
    root = Path(source).resolve()
    here = str(root / folder)
    discovery = env | {"MISE_SAFE": "1", "MISE_IDIOMATIC_VERSION_FILE_ENABLE_TOOLS": ""}
    try:
        listed = json.loads(_run([*probe, "--no-env", "config", "ls", "--json"], here, discovery) or "[]")
    except ValueError:
        return []
    if not listed:
        return []
    shown = [line.rpartition(": ") for line in (_run([*probe, "trust", "--show"], here, env) or "").split("\n") if line]
    approved = {Path(os.path.expanduser(where)).resolve(): status == "trusted" for where, _, status in shown}
    # mise before 2026.11.16 prints a line break in a root's name as it is: a row that isn't whole, or a root named
    # twice, could be a forged "trusted"
    if len(approved) != len(shown) or \
            any(not os.path.isabs(os.path.expanduser(where)) or status not in ("trusted", "untrusted") for where, _, status in shown):
        return []
    if not all(r.exists() for r in approved):  # a row mise wrote escaped: its file can't be judged
        return []
    found = []
    for entry in listed if isinstance(listed, list) else []:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or not path or not (where := Path(path).resolve()).is_relative_to(root) or \
                where == root or str(where) != os.path.normpath(path):
            continue  # a global config or one above the project: never copied; nor a link, which mise before
            # 2026.11.16 trusts by the folder that holds it, not by its target's
        roots = [approved[r] for r in (where, *where.parents[:4]) if r in approved and r.is_relative_to(root)]
        if not roots or not all(roots):
            continue
        rel = where.relative_to(root)
        own = files.read_beneath(root, rel, 1 << 20)
        if own is not None and files.read_beneath(copy, rel, 1 << 20) == own and \
                os.pathsep not in (copied := os.path.realpath(copy / rel)):
            found.append(copied)
    return found
