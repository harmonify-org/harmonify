"""Whether harmonify can be replaced now, for the installer: `python -I -m harmonify.system.busy`, run with
the installed harmonify's own Python. Exit 0: free; 3: a migration runs or waits, or another tool-using command holds
the shared lock; 4: it couldn't tell (the installer says so and goes on). Nothing is printed: the installers run it
with its output thrown away, and Windows PowerShell 5.1 can stop a script on a program's error output."""

from __future__ import annotations

import sys

BUSY, UNKNOWN = 3, 4


def check() -> int:
    from harmonify import config
    from harmonify.migration import index

    if not config.config_path().is_dir():  # before setup: nothing can run
        return 0
    try:
        with index.shared("harmonify installer"):  # a one-second try: a run holds it for its whole life
            return BUSY if index.running() is not None else 0  # a migration holding only its own run lock
    except config.ConfigError as e:
        return BUSY if e.key in ("lock.migration_running", "lock.busy") else UNKNOWN


def main() -> int:
    try:
        return check()
    except BaseException:  # noqa: BLE001 - a broken install, a damaged config.json: "couldn't tell", never a traceback
        return UNKNOWN


if __name__ == "__main__":
    sys.exit(main())
