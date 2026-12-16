"""harmonify-build: the build-fix agent's tool. harmonify runs the build (Gradle, or Xcode for an iOS app); this tool
only asks it to, and looks at files.

  harmonify-build build                 build the debug app (or join the build already running); waits up to 9 minutes
  harmonify-build wait                  wait up to 9 more minutes for the running build, or show the last result
  harmonify-build files [DIR] [GLOB]    list files (default: the whole project)
  harmonify-build grep [-i] REGEX [DIR...]   search file contents
  harmonify-build grep --file F [DIR...]   the same with the pattern in file F: for a pattern with a double quote
"""

from __future__ import annotations

import os

from harmonify.system import env as _env

_env.agent_tool()  # first: no API key the AI tool holds reaches anything this tool starts

import fnmatch  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

from harmonify.agent import capped, safe_text, stream  # noqa: E402
from harmonify.system import host  # noqa: E402

ROOT = Path(os.environ.get("HARMONIFY_BUILD_COPY") or ".").resolve()


def _key(rel: str) -> str:
    """`rel` (with /) as this computer compares names (host.fold), name by name: Windows' fold turns / into \\."""
    return "/".join(map(host.fold, rel.split("/")))


# the withheld files and the build output folders, relative to ROOT: never listed or searched
# compared as this computer compares names: on APFS KEYSTORE.properties opens keystore.properties
SKIP = frozenset(map(_key, json.loads(os.environ.get("HARMONIFY_SKIP") or "[]")))
MAX_FILE = 2 << 20  # a bigger file isn't searched


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix() if p != ROOT else "."


def _skipped(rel: str) -> bool:
    rel = _key(rel)
    return any(rel == s or rel.startswith(s + "/") for s in SKIP)


def _inside(path: str) -> Path:
    p = None if stream(path) else Path(path).resolve()
    if p is None or not (p == ROOT or ROOT in p.parents) or _skipped(_rel(p)):
        sys.exit(f"refused: {path} is not a project file harmonify lets you read")
    return p


def _walk(top: Path):
    """Every file under `top` (links are listed by name, never entered), the skipped paths left out."""
    if top.is_file():
        yield top
        return
    for folder, dirs, names in os.walk(top):  # followlinks=False: a link to a folder is never entered
        base = Path(folder)
        dirs[:] = sorted(d for d in dirs if not _skipped(_rel(base / d)) and not os.path.isjunction(base / d))
        for n in sorted(names):
            if not _skipped(_rel(base / n)):
                yield base / n


def list_files(a: list[str]) -> None:
    top = _inside(a[0] if a else ".")
    pattern = a[1] if len(a) > 1 else "*"
    out = [_rel(p) for p in _walk(top) if fnmatch.fnmatch(p.name, pattern)]
    print(capped(out, "more files: add a pattern", keep=2000))


def _text(p: Path) -> str | None:
    return safe_text(p, MAX_FILE)


def grep(a: list[str]) -> None:
    from harmonify.agent.hmfy.search import grep_flags

    ignore_case, a = grep_flags(a, "harmonify-build")
    if a[:1] == ["--file"] and len(a) > 1:  # the pattern from a file the agent wrote (Windows PowerShell 5.1 drops
        text = _text(_inside(a[1]))  # the double quotes inside an argument when it starts a program)
        if text is None:
            sys.exit(f"--file {a[1]}: not a readable text file")
        a = [text.removesuffix("\n").removesuffix("\r"), *a[2:]]
    if not a:
        sys.exit("usage: harmonify-build grep [-i] [--] REGEX [DIR...]")
    try:
        rx = re.compile(a[0], re.IGNORECASE if ignore_case else 0)
    except re.error as e:
        sys.exit(f"bad REGEX: {e}")
    found: list[str] = []
    for top in [_inside(d) for d in a[1:]] or [ROOT]:
        for p in _walk(top):
            for i, line in enumerate((_text(p) or "").splitlines(), 1):
                if rx.search(line):
                    found.append(f"{_rel(p)}:{i}:{line[:300]}")
    print(capped(found, "more matches: narrow the pattern or the folder", keep=400) or "no match")


def ask(request: str) -> None:
    """One build request to harmonify (the run's relay, or its mailbox under a sandboxed AI tool); exit 0 on BUILD OK."""
    from harmonify.agent.hmfy.harmonyos import _ask

    ok, text = _ask(request)
    print(text)
    sys.exit(0 if ok else 1)


def main(argv: list[str]) -> None:
    c, a = (argv[0], argv[1:]) if argv else ("", [])
    cmds = {"build": lambda: ask("android-build"), "wait": lambda: ask("android-build-wait"),
            "files": lambda: list_files(a), "grep": lambda: grep(a)}
    if c not in cmds:
        sys.exit(__doc__)
    cmds[c]()


def run() -> None:
    """The `harmonify-build` command (pyproject's [project.scripts])."""
    main(sys.argv[1:])


if __name__ == "__main__":
    run()
