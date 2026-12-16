"""harmonify list [NAME]: the migrations, newest first; NAME keeps only that app's. In a terminal a page to look
around in (migrations.browse), else one line per migration."""

from __future__ import annotations

import sys

from harmonify import config
from harmonify.cli import migrations
from harmonify.messages import t
from harmonify.migration import index


def run(args: list[str]) -> int:
    if len(args) > 1:
        print(t("help.list.details"), file=sys.stderr)
        return 2
    views = index.views()
    if args:
        key = args[0].casefold()  # as index.find: a full name first, else the app part or the app
        kept = [v for v in views if v.entry.name.casefold() == key] or [
            v for v in views if key in (v.entry.name.rpartition("_")[0].casefold(), v.entry.app.casefold())]
        if views and not kept:
            raise config.ConfigError.keyed("status.unknown", name=args[0],
                                           names=", ".join(v.entry.name for v in views))
        views = kept
    if views and migrations.screen_fits():
        migrations.browse(views)  # then the lines: what was looked at stays on the terminal, whole, to copy
    print("\n".join(migrations.listing(views)))
    return 0
