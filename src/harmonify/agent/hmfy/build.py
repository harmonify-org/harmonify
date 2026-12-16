"""hmfy build: ohpm + hvigor on ./migrated (harmonify.toolchain.hvigor), printed for the agent."""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import sys
from pathlib import Path

from harmonify.system import env, files, network
from harmonify.toolchain import baseline, hvigor

from . import guards
from .locks import lock
from .settings import APP, MAILBOX, PROXY_FILE

# the hash of ./migrated the last build was made from ("failed <hash>": that build failed), under the work folder
STAMP = ".harmonify/built-snapshot"
MOVED = "./migrated changed during the build: run hmfy build again before installing"
STALE = "refused: ./migrated changed since the last BUILD OK: run hmfy build first"
FAILED = "refused: the last build of this code failed (hmfy build shows the errors)"


def snapshot(app: Path | None = None) -> str:
    from harmonify.migration import endings  # only here: hmfy stays light

    return endings.project_snapshot(app or APP)


def built_hash() -> str:
    """The hash of ./migrated when the last build was made from it and passed; else exits with the refusal."""
    try:
        fd = files.open_beneath(APP.parent, STAMP, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as f:  # a regular file only: a planted FIFO never hangs the install
            stamp = f.read(200).decode() if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else ""
    except (OSError, ValueError):
        stamp = ""
    now = snapshot()
    if stamp == now:
        return now
    sys.exit(FAILED if stamp == "failed " + now else STALE)


def build(wait: bool = False) -> None:
    """`hmfy build`. In harmonify's box (a mailbox): harmonify builds this migration's ./migrated in its build box
    (the `harmonyos-build` request, which names nothing: harmonify knows which folder); `hmfy build wait` only waits
    for the build already running (`harmonyos-build-wait`) and gives its result, never starting another."""
    if MAILBOX:
        from .harmonyos import _ask

        ok, text = _ask("harmonyos-build-wait" if wait else "harmonyos-build")
        print(text)
        sys.exit(0 if ok else 1)
    if wait:  # without harmonify's build service the build runs in this command: nothing is left to wait for
        sys.exit("refused: hmfy build wait follows a build harmonify runs for a sandboxed AI; run hmfy build")
    # under Codex: the proxy harmonify resolved for the round, read from its private file
    code, text = run(APP, proxy_base(PROXY_FILE) if PROXY_FILE else None)
    print(text)
    if code:
        sys.exit(code)


def run(app: Path, base: dict[str, str] | None = None) -> tuple[int, str]:
    """One build of `app` (a work folder's migrated/) as the agent sees it: (exit code, text), the stamp written in
    its work folder first, held to its migration's baseline. `base`: hvigor.build's."""
    work = app.parent
    held_to = baseline.read(work.parent)
    # the build lock held across both hashes and the stamp: a build waiting on it never sees this one's ohpm writes
    with lock(hvigor.build_lock(), "build", wait=1800) as fd:
        with contextlib.suppress(OSError):  # gone first: a build that raises leaves none, nor does a moved hash
            files.unlink_beneath(work, STAMP)
        hvigor.restore(app, held_to)  # before the first hash: the build's own restore then changes nothing
        before = snapshot(app)
        r = hvigor.build(app, base=base, held=fd, held_to=held_to)
        after = snapshot(app)
        # before any print: `hmfy build | head -1` closes the pipe after the first line; no stamp refuses the install
        if before == after:
            with contextlib.suppress(OSError), os.fdopen(files.open_own(work, STAMP, mode=0o644), "w",
                                                     encoding="utf-8") as f:
                f.write(after if r.ok else "failed " + after)
    code, text = _show(r)
    return code, text + ("\n" + MOVED if before != after else "")


def _show(r: hvigor.Result) -> tuple[int, str]:
    """The build's result for the agent, and 1 when it failed."""
    if r.errors[:1] in ([hvigor.OHPM_FAILED], [hvigor.REFUSED]):
        return 1, "\n".join(r.errors[:2])
    if r.api:
        out = ["BUILD FAILED: the app must run on API " + str(r.min_api) + " and up", "\n".join(r.api[:40])]
        if any("needs API" in p and not p.startswith("the library") for p in r.api):  # app code only
            out.append(guards.FIX.replace(f"API {guards.MIN_API}", f"API {r.min_api}"))
            if any(re.search(r"needs API \d+\.", p) for p in r.api):  # only API 26.0.0 on is written x.y.z
                out.append(guards.FIX_26)
        return 1, "\n".join(out)
    if not r.ok:
        return 1, "BUILD FAILED\n" + "\n".join(r.errors)[:12000]
    out = ["BUILD OK " + (r.hap.as_posix() if r.hap else "")]
    out += [f"still the template's: {value}; set it to the original app's" for value in r.left]
    if r.warnings:
        out.append(f"{len(r.warnings)} ArkTS warnings, first 3:\n" + "\n".join(r.warnings[:3]))
    return 0, "\n".join(out)


def proxy_base(path: str) -> dict[str, str]:
    """The build's starting environment under Codex: the allowed list without any proxy name (either case), plus the
    proxy file's uppercase names with the login and the certificate bundle; no proxy when the round has no file."""
    try:
        data = json.loads(open(path, encoding="utf-8").read())
    except (OSError, ValueError):
        data = {}
    given = {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    return {k: v for k, v in env.allowed().items() if k.upper() not in network.PROXY_VARS} | given
