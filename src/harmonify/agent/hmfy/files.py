"""hmfy cp, mv and rm: file changes confined to ./migrated (copies also from ./source)."""

from __future__ import annotations

import os
import shutil

from harmonify.system import files as system_files

from .search import _inside
from .settings import APP


def _junctions(folder: str, names: list[str]) -> list[str]:
    """copytree's ignore: a junction (Windows) is never entered, so nothing behind it is copied."""
    return [n for n in names if os.path.isjunction(os.path.join(folder, n))]


def files(op: str, a: list[str]) -> None:
    src_root = APP.parent / "source"
    if op == "rm":
        p = _inside(a[0], APP)
        system_files.remove_tree(APP, str(p.relative_to(APP)))  # a link inside is removed itself, never followed
    elif op == "cp":
        s, d = _inside(a[0], src_root, APP), _inside(a[1], APP)
        d.parent.mkdir(parents=True, exist_ok=True)
        roots = (src_root.resolve(), APP.resolve())
        if s.is_dir():
            shutil.copytree(s, d, dirs_exist_ok=True, symlinks=True, ignore=_junctions)
        else:
            shutil.copy2(s, d)
        todo = [d]
        while todo:
            f = todo.pop()
            if system_files.is_link(f):  # a link may point anywhere: keep only links inside the work folder
                t = f.resolve()
                if not any(t == r or r in t.parents for r in roots):
                    system_files.remove_tree(f.parent, f.name)
                continue
            # writable (the source copy is read-only), never executable
            f.chmod((f.stat().st_mode | 0o200) & ~0o111 if f.is_file() else f.stat().st_mode | 0o700)
            if f.is_dir():
                todo += f.iterdir()
    else:
        s, d = _inside(a[0], APP), _inside(a[1], APP)
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(s, d)
    print("ok")
