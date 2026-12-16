"""The agent's tools as commands (hmfy, harmonify-build). Each restarts its tool as `python -I -X utf8 -m <module>`,
so no PYTHONPATH, PYTHONHOME or user site-packages from the customer's shell startup files shadows a module, and the
text is UTF-8 whatever the code page. Kept outside the harmonify package, whose import loads more of the standard
library."""

import os
import sys


def _again(module: str) -> None:
    argv = [sys.executable, "-I", "-X", "utf8", "-m", module, *sys.argv[1:]]
    if os.name != "nt":
        os.execv(sys.executable, argv)  # the same process: its exit code and signals are the tool's
    # Windows: execv starts a new process and ends this one at once, so the caller would see an early end.
    # PYTHONPATH's folders come off the path before subprocess (and what it imports) loads.
    shadow = {os.path.normcase(os.path.abspath(p)) for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p}
    sys.path[:] = [p for p in sys.path if p and os.path.normcase(os.path.abspath(p)) not in shadow]
    import subprocess

    sys.exit(subprocess.call(argv))


def hmfy() -> None:
    _again("harmonify.agent.hmfy")


def harmonify_build() -> None:
    _again("harmonify.agent.buildfix")
