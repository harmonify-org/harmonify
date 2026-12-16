"""harmonify cache [clean]: what harmonify downloaded, how big it is and what uses it; `clean` deletes what nothing
needs, after showing it and asking. Refused while a migration runs (the shared lock); reading always works."""

from __future__ import annotations

import sys

from harmonify import cache, terminal, toolchain
from harmonify.cli import migrations
from harmonify.messages import printable, t
from harmonify.migration import index
from harmonify.terminal import NotATerminal

SDK_LABELS = ("platform-tools", "emulator", "build-tools", "ndk", "cmake")  # cache.kind.<first folder>
SDK_NUMBERED = ("platforms", "system-images")  # their next folder names the Android version: android-34


def _what(r: cache.Row) -> str:
    if r.kind in cache.VERSIONED:
        return t(f"cache.kind.{r.kind}")
    if r.kind == cache.SDK:
        first, _, rest = r.name.partition("/")
        if first in SDK_NUMBERED:
            return t(f"cache.kind.{first}", n=rest.split("/")[0].removeprefix("android-"))
        return t(f"cache.kind.{first}") if first in SDK_LABELS else t("cache.kind.android", path=r.name)
    return t(f"cache.{r.kind}")


def _size(r: cache.Row) -> str:
    shown = toolchain.size(r.size)
    return t("cache.at_least", size=shown) if r.partial else shown


def _used_by(r: cache.Row) -> str:
    if r.shared:
        words = t("cache.all")
    else:
        mine = [t("cache.harmonify_tools" if r.default == "java" else "cache.harmonify")] if r.default else []
        words = ", ".join([*mine, *(f"{printable(v.entry.name)} ({migrations._word(v)})" for v in r.users)]) or "–"
    return f"{words} {t('cache.no_redownload')}" if r.kind == "harmonyos" else words


def table(rows: list[cache.Row]) -> list[str]:
    """The header and one row per item, aligned by display width (CJK counts 2)."""
    head = tuple(t(f"cache.head.{k}") for k in ("what", "version", "size", "used_by"))
    body = [(_what(r), r.version or "–", _size(r), _used_by(r)) for r in rows]
    widths = [max(terminal._width(x[i]) for x in [head, *body]) for i in range(3)]
    return ["   ".join([*(migrations._pad(x[i], widths[i]) for i in range(3)), x[3]]).rstrip() for x in [head, *body]]


def _show() -> int:
    rows = cache.inventory()
    total, free = sum(r.size for r in rows or []), sum(r.size for r in rows or [] if r.freeable)
    end = t("cache.total", total=toolchain.size(total), free=toolchain.size(free)) if free else \
        t("cache.total_only", total=toolchain.size(total))  # nothing to free: no pointer to clean
    lines = [*table(rows), end] if rows else [t("cache.empty")]
    print("\n".join([*lines, *(t("cache.old_folder", folder=p) for p in cache.left_in_place())]))
    return 0


def _clean() -> int:
    if not terminal.is_interactive():
        raise NotATerminal(t("cache.need_terminal"))
    with index.shared("cache clean"):  # refused while a migration runs or waits: lock.migration_running
        rows = cache.inventory()
        plan = [r for r in rows or [] if r.freeable]
        if not plan:
            print(t("cache.empty" if not rows else "cache.nothing"))
            return 0
        print("\n".join([t("cache.plan"), *("  " + line for line in table(plan))]))
        if not terminal.confirm(t("cache.ask", size=toolchain.size(sum(r.size for r in plan))), default=False):
            return 1  # No or Esc: nothing deleted
        freed, failed = cache.clean(plan)
    for path, why in failed:
        print(t("cache.failed", path=path, error=why), file=sys.stderr)
    print(t("cache.freed", size=toolchain.size(freed)))
    return 1 if failed else 0


def run(args: list[str]) -> int:
    if not args:
        return _show()
    if args == ["clean"]:
        return _clean()
    print(t("help.cache.details"), file=sys.stderr)
    return 2
