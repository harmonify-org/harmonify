"""`ls` inside harmonify's sandbox on Windows, where Git's ls can't run (MSYS2 can't start in an AppContainer):
`python -I -m harmonify_tools.ls [-aAlR1dhF] [path...]` (outside the harmonify package, whose start
it would wait for on every call), GNU ls's output for those options, sorted by name."""

from __future__ import annotations

import os
import sys
import time

OPTIONS = "aAlR1dhF"
LONG = {"--all": "a", "--almost-all": "A", "--recursive": "R", "--directory": "d", "--human-readable": "h",
        "--classify": "F"}


def _size(n: int, human: bool) -> str:
    if not human:
        return str(n)
    for unit in ("", "K", "M", "G", "T"):
        if n < 1024 or unit == "T":
            return f"{n}{unit}" if not unit or n >= 10 else f"{n:.1f}{unit}"
        n /= 1024  # type: ignore[assignment]
    return str(n)


def _line(path: str, name: str, flags: set[str]) -> str:
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return name
    folder = os.path.isdir(path)
    shown = name + ("/" if folder and "F" in flags else "")
    if "l" not in flags:
        return shown
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
    return f"{'d' if folder else '-'} {_size(st.st_size, 'h' in flags):>8} {when} {shown}"


def _names(folder: str, flags: set[str]) -> list[str]:
    names = sorted(os.listdir(folder), key=str.lower)
    if "a" in flags:
        return [".", "..", *names]
    return names if "A" in flags else [n for n in names if not n.startswith(".")]


def main(argv: list[str]) -> int:
    flags: set[str] = set()
    paths: list[str] = []
    for i, a in enumerate(argv):
        if a == "--":
            paths += argv[i + 1:]
            break
        if a in LONG:
            flags.add(LONG[a])
        elif a.startswith("-") and len(a) > 1:
            if bad := [c for c in a[1:] if c not in OPTIONS]:
                print(f"ls: option -{bad[0]} isn't supported in harmonify's sandbox (it takes -{OPTIONS})",
                      file=sys.stderr)
                return 2
            flags |= set(a[1:])
        else:
            paths.append(a)
    paths = paths or ["."]
    code, first = 0, True
    files = [p for p in paths if "d" in flags or not os.path.isdir(p)]
    for p in files:
        if not os.path.lexists(p):
            print(f"ls: cannot access '{p}': No such file or directory", file=sys.stderr)
            code = 2
        else:
            print(_line(p, p, flags))
            first = False
    todo = [p for p in paths if p not in files]
    while todo:
        folder = todo.pop(0)
        try:
            names = _names(folder, flags)
        except OSError as e:
            print(f"ls: cannot open directory '{folder}': {e.strerror}", file=sys.stderr)
            code = 2
            continue
        if len(paths) > 1 or "R" in flags:
            print(f"{'' if first else chr(10)}{folder}:")
        first = False
        for n in names:
            print(_line(os.path.join(folder, n), n, flags))
        if "R" in flags:
            inner = [os.path.join(folder, n) for n in names if n not in (".", "..")]
            todo[:0] = [d for d in inner if os.path.isdir(d) and not os.path.islink(d)]
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
