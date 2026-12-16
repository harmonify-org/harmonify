"""harmonify status [NAME]: one migration in detail; with no name the running one, else the list."""

from __future__ import annotations

import sys

from harmonify.cli import list as list_command
from harmonify.cli import migrations
from harmonify.messages import t
from harmonify.migration import index


def run(args: list[str]) -> int:
    if len(args) > 1:
        print(t("help.status.details"), file=sys.stderr)
        return 2
    if args:
        entry = migrations.pick(args[0])
    elif (entry := index.running()) is None:
        return list_command.run([])
    views = index.views() if migrations.screen_fits() else []
    at = next((i for i, v in enumerate(views) if v.entry.folder == entry.folder), None)
    # the lines are printed whole after the page closes, so they can be copied into a problem report
    view = migrations.browse(views, at) if at is not None else index.view(entry)
    print("\n".join(migrations.detail(view)))
    return 0
