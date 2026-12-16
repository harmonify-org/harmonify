"""hmfy files and hmfy grep: read-only looks into ./source, ./migrated and the SDK."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from harmonify.agent import capped, stream

from .settings import APP, sdk_ets, sh


def _inside(path: str, *roots: Path, read: bool = False) -> Path:
    p = None if stream(path) else Path(path).resolve()
    if p is None or not any(p == r or r in p.parents for r in roots) or (p == APP and not read):
        sys.exit(f"refused: {path} is not inside {' or '.join(r.as_posix() for r in roots)}")
    return p


def _readable(path: str) -> Path:
    return _inside(path, APP.parent / "source", APP, *sdk_ets(), read=True)


def _shown(p: Path) -> str:
    """`p` as the agent sees it on every OS: relative to the work folder when inside it, with `/`."""
    return (p.relative_to(Path.cwd()) if p.is_relative_to(Path.cwd()) else p).as_posix()


def list_files(a: list[str]) -> None:
    root = _readable(a[0] if a else "source")
    pat = a[1] if len(a) > 1 else "*"
    out = sorted(_shown(p) for p in root.rglob(pat) if p.is_file() and "build" not in p.relative_to(root).parts[:-1])
    print(capped(out, "more files: add a pattern", keep=2000))


GREP_LETTERS = set("ABCDEFGHILPRUVZabcdefhilmnoqrsuvwxz")  # GNU grep's short options: -> or -Xmx is a pattern


def _flag(arg: str) -> bool:
    return bool(re.fullmatch(r"--[a-z][a-z-]*(=.*)?", arg, re.S) and arg != "--file"
                or (m := re.fullmatch(r"-([A-Za-z]+)\d*", arg)) is not None and set(m[1]) <= GREP_LETTERS)  # -A3


def grep_flags(a: list[str], tool: str) -> tuple[bool, list[str]]:
    """The grep flags agents type out of habit, before the pattern or, as GNU grep takes them, after it where
    no such file is: -i is honoured; -n, -r, -R, -E, -I and -H are what the search does anyway; any other grep option
    is refused by name, never read as the pattern or a folder. `--` before the pattern ends them."""
    flags: list[str] = []
    while a and (_flag(a[0]) or a[0] == "--"):
        flag, a = a[0], a[1:]
        if flag == "--":
            break
        flags.append(flag)
    n = 2 if a[:1] == ["--file"] else 1  # the pattern, or --file and its file
    rest = [d for d in a[n:] if d != "--" and not (_flag(d) and not os.path.lexists(d))]
    flags += [d for d in a[n:] if d not in rest and d != "--"]
    for flag in flags:
        if flag.startswith("--") or set(flag[1:]) - set("inrREIH"):
            sys.exit(f"{tool} grep: {flag} isn't supported: only -i (lines are always numbered; for the lines around"
                     f" a match, read the file); to search for {flag} itself, put -- before it. Usage: {tool} grep"
                     f" [-i] [--] REGEX [DIR...]")
    if len(a) < n:
        sys.exit(f"usage: {tool} grep [-i] [--] REGEX [DIR...]")
    return any("i" in f for f in flags), [*a[:n], *rest]


def grep(a: list[str], ignore_case: bool = False) -> None:
    case = ("-i",) if ignore_case else ()
    roots = [_readable(d) for d in a[1:]] or [_readable("source"), _readable("migrated")]
    # the pattern from a file (-f), never on the command line, where a double quote broke Git for Windows' grep.exe
    # ("Trailing backslash"); the same file on every OS
    fd, name = tempfile.mkstemp(prefix="hmfy-grep-", suffix=".txt")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(os.fsencode(a[0]) + b"\n")  # the argument's own bytes on POSIX
        if os.name == "nt":
            runs = [_git_grep(name, root, len(roots) > 1, case) for root in roots
                    if not (root.name in SKIP and root.is_dir())]  # GNU grep's --exclude-dir skips one named so
        else:  # -h for a lone file: GNU grep doesn't name it, macOS's grep -r does
            lone = ["-h"] if len(roots) == 1 and roots[0].is_file() else []
            runs = [sh(["grep", "-rnI", "-E", *case, *(f"--exclude-dir={d}" for d in SKIP), *lone, "-f", name,
                        *map(_shown, roots)], timeout=120)]
    finally:
        os.unlink(name)
    out = "".join(r.stdout for r in runs)
    if not out and (failed := [r for r in runs if r.returncode > 1]):  # grep's own error (a bad pattern): said
        sys.exit(f"hmfy grep: {failed[0].stderr.strip()[:300] or f'grep failed (exit {failed[0].returncode})'}")
    lines = [line[:300] for line in out.splitlines()]
    print(capped(lines, "more matches: narrow the pattern or the folder", keep=400) or "no match")


SKIP = ("build", "oh_modules", ".hvigor")


def _git_grep(pattern: str, root: Path, named: bool, case: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    """Windows: `git grep --no-index` over `root`, with GNU grep's output (each line its path as given, a lone file's
    without). Git for Windows' grep.exe is an MSYS program, which can't start in harmonify's sandbox (MSYS makes an
    object in Windows' global namespace, which an AppContainer may not: 0xC0000142, measured), and git.exe isn't; its
    grep is the same GNU regex. It reads no folder outside its own, so one run per root, started in it: never `git -C`,
    whose change of folder Windows' process container refuses where it only reads (an SDK in the home folder; a
    process started there runs, measured). GIT_DIR names no repository, so it never looks above the folder for one (a
    parent a box can't read stopped it there)."""
    from harmonify.system import git

    if (found := git.program()) is None:
        sys.exit("hmfy grep: Git for Windows isn't installed on this computer; use hmfy files and read the files")
    one = root.is_file()
    env = os.environ | {"GIT_DIR": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    r = sh([str(found), "-c", "core.quotePath=false", "grep", "--no-index", "--no-color", "-n", "-I", "-E", *case, "-f", pattern,
            *(["-h"] if one else []), "--", root.name if one else ".", *(f":(exclude,glob)**/{d}/**" for d in SKIP)],
           timeout=120, env=env, cwd=root.parent if one else root)
    head = f"{_shown(root)}:" if one and named else "" if one else f"{_shown(root)}/"
    r.stdout = "".join(f"{head}{line}\n" for line in r.stdout.split("\n") if line)
    return r
