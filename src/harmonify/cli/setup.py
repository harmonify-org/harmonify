"""harmonify setup: the setup wizard. No arguments; needs a terminal; refused when elevated or root and while a
migration runs or waits."""

from __future__ import annotations

import sys

from harmonify import setup, terminal
from harmonify.messages import t
from harmonify.system import host


def refuse_elevated() -> bool:
    """Prints the refusal and returns True when harmonify runs elevated or as root: everything it made would belong to
    that account, and a later normal run could neither update nor delete it."""
    if not host.elevated():
        return False
    print(t("elevated.windows" if sys.platform == "win32" else "elevated.linux"), file=sys.stderr)
    return True


def run(args: list[str]) -> int:
    if args:
        from harmonify.cli import _unknown

        return _unknown(" ".join(["setup", *args]))
    terminal.require_terminal("setup")
    if refuse_elevated():
        return 1
    return setup.run_setup()
