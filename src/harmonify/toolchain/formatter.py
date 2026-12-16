"""A HarmonyOS project's ArkTS made readable for the people who take it over: the AI often writes a
whole component on one line. formatter.js breaks and indents the lines with the SDK's own ArkTS parser and rewrites
a file only when its syntax tree stays the same. Some rules only the compiler knows (no line break before `=>`), so
`checked` proves the result with a build and takes back what that build rejects: a formatted project always builds."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from harmonify import config
from harmonify.agent.hmfy.locks import lock
from harmonify.system import env as system_env
from harmonify.system import files
from harmonify.toolchain import hvigor, paths

SCRIPT = Path(__file__).with_name("formatter.js")
KEPT = ".harmonify/unformatted"  # beside the app, in the build's scratch folder: each rewritten file as it was
SECONDS = 600  # 10 s for the largest of nine real apps (19,000 lines)
TRIES = 3  # builds spent taking back single line breaks, before a file the build rejects goes back as it was
LIMIT = 64 * 1024 * 1024


@dataclass
class Formatted:
    result: hvigor.Result  # the build of what is in the app now
    ran: bool = False  # the formatter ran: without it nothing is known about the code's format
    files: dict[str, bytes] = field(default_factory=dict)  # each formatted file, and what it was before
    left: list[str] = field(default_factory=list)  # files that stay as they were: unsafe to format, or the build's


def loader(tools: Path) -> Path | None:
    """The build's own ArkTS parser in these tools' SDK: the `ets-loader` folder with its TypeScript and the
    tsconfig.json that holds the ArkTS settings. Found by what it holds, not by a fixed path: the Command Line Tools
    and DevEco Studio needn't keep it in the same place, and the SDK has other folders of that name. In `sdk/default`
    first, the SDK harmonify builds with, and never one a link leads to outside the SDK (a box can't read it)."""
    sdk = tools / "sdk"
    inside = os.path.realpath(sdk)
    for start in (sdk / "default", sdk):
        for top, dirs, names in os.walk(start):
            here = Path(top)
            if here.name == "ets-loader" and "tsconfig.json" in names:
                with contextlib.suppress(OSError):
                    if ((here / "node_modules/typescript/lib/typescript.js").is_file()
                            and '"ets"' in (here / "tsconfig.json").read_text(encoding="utf-8", errors="replace")
                            and Path(os.path.realpath(here)).is_relative_to(inside)):
                        return here
            dirs[:] = sorted(d for d in dirs if d != "node_modules") if len(here.relative_to(sdk).parts) < 8 else []
    return None


def _run(app: Path, *joins: str) -> dict:
    """formatter.js on `app` in harmonify's build box: it reads code the AI wrote, so it writes only `app` and the
    scratch folder beside it and reaches no network. Under the build lock: Windows' drive letters are taken there.
    What it printed; {} when it couldn't run (nothing is formatted then, which no build depends on)."""
    from harmonify.system import box

    scratch = app.parent / ".harmonify"
    try:
        sdk = config.harmonyos_tools_dir()
        if files.is_link(app) or not box.available().ok or (parser := loader(sdk)) is None:
            return {}
        for rel in (KEPT, ".harmonify/tmp"):
            files.make_beneath(app.parent, rel)
        base = system_env.allowed() | system_env.run_marker()
        readable = (sdk, *(box.program_paths() if sys.platform == "win32" else ()))
        with (lock(hvigor.build_lock(), "format", wait=1800) as fd,
              box.seen((sdk, app, scratch, hvigor.home())) as at):
            env = hvigor.box_env(hvigor.env(at(sdk), base, h=at(hvigor.home())), at(scratch)) | at.env()
            if sys.platform == "win32":  # a home of the box's own, as the build's
                env = box.own_home(at(scratch / "home"), env)
            r = hvigor.sh([str(paths.node(at(sdk))), str(at(SCRIPT)), str(at(parser)), str(at(app)),
                           str(at(app.parent / KEPT)), *joins], SECONDS, cwd=at(app), env=env, hold=fd, ro=readable,
                          rw=(app, scratch), name="format", loopback=False)
        out = json.loads((r.stdout.strip().splitlines() or [""])[-1]) if r.returncode == 0 else {}
    except (OSError, ValueError):
        return {}
    except SystemExit as e:  # no tools set, or the build lock stayed busy
        if isinstance(e.code, int):
            raise
        return {}
    return out if isinstance(out, dict) else {}


def _saved(app: Path) -> set[str]:
    """The files whose originals are in KEPT: what the formatter rewrote, also when it was stopped before saying so
    (a save it was stopped in is under its temp name, never one of them)."""
    top = app.parent / KEPT
    return {(Path(folder) / name).relative_to(top).as_posix() for folder, _, names in os.walk(top) for name in names
            if name.endswith(".ets")}


def _original(app: Path, rel: str) -> bytes | None:
    return files.read_beneath(app.parent, f"{KEPT}/{rel}", LIMIT)


def _restore(app: Path, rels: set[str]) -> None:
    for rel in rels:
        if (data := _original(app, rel)) is not None:
            files.replace_beneath(app, rel, data, 0o644)


def _named(app: Path, rels: set[str], errors: list[str]) -> dict[str, list[int]]:
    """The formatted files a failed build's errors name, each with the lines named (`<app>/<file>:<line>:<column>`)."""
    text = "\n".join(errors)
    found = {rel: [int(n) for n in re.findall(
        re.escape(app.name) + r"[\\/]" + r"[\\/]".join(map(re.escape, rel.split("/"))) + r":(\d+):\d+", text)]
        for rel in rels}
    return {rel: lines for rel, lines in found.items() if lines}


def checked(app: Path, built: hvigor.Result, build: Callable[[], hvigor.Result]) -> Formatted:
    """Formats `app`, whose build just passed as `built`, and proves it by building again with `build`. When that
    build fails, the fault is the formatter's: each file the errors name gets the named lines joined to the line
    before (TRIES builds), then goes back as it was, and at last every file does. An error or a stop on the way puts
    every file back first."""
    try:
        files.remove_tree(app.parent, KEPT)  # a killed run's: the code that just built is what counts now
    except OSError:
        return Formatted(built)
    try:
        said = _run(app)
        left = {str(x[0]) for x in said.get("left", ()) if x}
        kept = _saved(app) - left  # one it says it left was saved, then couldn't be written
        result = build() if kept else built
        for attempt in range(TRIES + 2):
            if result.ok or not kept:
                break
            named = _named(app, kept, result.errors)
            if named and attempt < TRIES:
                joins = [f"{rel}:{line}" for rel, lines in named.items() for line in lines]
                back = set(named) - set(_run(app, *joins).get("joined", ()))
            else:
                back = set(named) if named and attempt == TRIES else set(kept)
            _restore(app, back)
            kept -= back
            left |= back
            result = build()
        was = {rel: data for rel in kept if (data := _original(app, rel)) is not None}
        return Formatted(result, "formatted" in said, was, sorted(left))
    except BaseException:
        _restore(app, _saved(app))  # all it rewrote, also what a stop kept it from listing
        raise
    finally:
        files.remove_tree(app.parent, KEPT)
