"""Rebuilds a migration's report from what is on disk (a developer command; it changes nothing else in the folder):

  python -I -m harmonify.report <migration folder>

Refused while the migration is in use (a run, or harmonify serving installs): a run writes it when it ends."""

import contextlib
import sys
from pathlib import Path

from harmonify import config, terminal
from harmonify.migration import layout
from harmonify.report import render


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python -I -m harmonify.report <migration folder>")
    m, _ = layout.open(Path(sys.argv[1]))
    with contextlib.ExitStack() as stack:
        try:  # wait=1: a status probe holding the lock for a moment never refuses a rebuild; shared: status says
            stack.enter_context(layout.take_run_lock(m, "report", wait=1, shared=True))  # stopped, not running
        except SystemExit as e:
            if isinstance(e, config.ConfigError):  # keyed: the settings folder, or the migration deleted while waiting
                raise
            sys.exit("this migration is in use (a run, or harmonify serving installs); build the report again when it "
                     "stops. A run writes its report when it ends.")
        print(terminal.printable(str(render.write(m))))


if __name__ == "__main__":
    try:
        main()
    except config.ConfigError as e:  # as the commands print it: a folder name in it can hold ESC
        sys.exit(terminal.error_text(e))
