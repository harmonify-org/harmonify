"""The installs index: which apps harmonify installed on which phone, across migrations, with the phone's own update
time of each, read right after the install. A user's own build of the same app, installed later from DevEco Studio or
Android Studio, has another time and is asked about. The user's answer to replacing an app harmonify didn't install
lives in the migration's record, never here: a yes covers one replace of that very app."""

from __future__ import annotations

import contextlib
from typing import Literal

from harmonify import config
from harmonify.migration import layout, log, records
from harmonify.migration.layout import Migration

FILE = "installs.json"
OLD = "installed.json"
LOG = log.logger("installs")
Kind = Literal["harmonyos", "android"]


def _old() -> list[dict]:
    """The older installed.json's bundles as entries with no update time; folded in at the first write."""
    try:
        data = config._load(config.config_path() / OLD)
    except config.ConfigError:
        return []
    return [{"kind": "harmonyos", "serial": serial, "app": app, "migration": "", "updated": "", "t": ""}
            for serial, apps in data.items() if isinstance(apps, list) for app in apps if isinstance(app, str)]


def _valid(e: object) -> bool:
    return isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("kind", "serial", "app", "updated"))


def entries() -> list[dict]:
    """Every entry, installed.json's included until it is folded in; [] when the index can't be read."""
    try:
        data = config._load(config.config_path() / FILE)
    except config.ConfigError as e:
        LOG.warning(f"{FILE} can't be read: {e}")
        data = {}
    raw = data.get("installs")
    return ([e for e in raw if _valid(e)] if isinstance(raw, list) else []) + _old()


def ours(kind: str, serial: str, app: str, updated: str) -> bool:
    """harmonify installed `app` on the phone, and the phone's update time `updated` is the one it recorded (either
    unreadable: ours, the rule before update times). Enough to install over it (its data kept), never to uninstall it:
    that takes `proven`."""
    return any((e["kind"], e["serial"], e["app"]) == (kind, serial, app)
               and (not e["updated"] or not updated or e["updated"] == updated) for e in entries())


def proven(kind: str, serial: str, app: str, updated: str) -> bool:
    """`ours` with both times read and equal: the only "ours" an uninstall without the user's yes may rely on."""
    return bool(updated) and any((e["kind"], e["serial"], e["app"], e["updated"]) == (kind, serial, app, updated)
                                 for e in entries())


def remember(kind: str, serial: str, app: str, migration: str, updated: str) -> None:
    """Records a confirmed install. Never raises: an index that can't be written is logged, and the next install is
    asked about, never wrongly replaced."""
    def change(data: dict[str, object]) -> None:
        old = data.get("installs") if isinstance(data.get("installs"), list) else []
        kept = [e for e in [*old, *_old()] if _valid(e)  # type: ignore[misc]
                and (e["kind"], e["serial"], e["app"]) != (kind, serial, app)]
        data["format"] = 1
        data["installs"] = kept + [{"kind": kind, "serial": serial, "app": app, "migration": migration,
                                    "updated": updated, "t": records.utc()}]

    try:
        config.update_file(FILE, change)
        with contextlib.suppress(FileNotFoundError):  # folded in: its bundles are in installs.json now
            (config.config_path() / OLD).unlink()
    except (OSError, config.ConfigError, SystemExit) as e:
        LOG.warning(f"the install of {app} on {serial} wasn't recorded in {FILE}: {e}")


def allowed(record: dict[str, object], kind: str, serial: str) -> bool | None:
    """The user's answer to replacing an app harmonify didn't install on that phone, in this migration: True (a yes
    not used yet), False, or None when not asked (or the question took its default)."""
    answers = record.get("replace")
    answer = answers.get(f"{kind}:{serial}") if isinstance(answers, dict) else None
    return True if seen(record, kind, serial) is not None else False if answer is False else None


def seen(record: dict[str, object], kind: str, serial: str) -> str | None:
    """A yes's app time: the phone's update time of the app when the user answered. The yes covers one replace of
    exactly that app; None without a yes."""
    answers = record.get("replace")
    answer = answers.get(f"{kind}:{serial}") if isinstance(answers, dict) else None
    return answer["seen"] if isinstance(answer, dict) and isinstance(answer.get("seen"), str) else None


def _record(m: Migration) -> dict[str, object]:
    try:
        return config._load(m.record_file)
    except config.ConfigError:  # unreadable: not asked
        return {}


def seen_in(m: Migration, kind: str, serial: str) -> str | None:
    """`seen` from the migration's record as it is now."""
    return seen(_record(m), kind, serial)


def used_up(m: Migration, kind: str, serial: str) -> None:
    """The yes for that phone is spent: its replace worked. Under the run lock; a record that can't be written is
    logged (the app is in the index now, so the yes can only match the same app time again)."""
    record = _record(m)
    answers = record.get("replace")
    if not isinstance(answers, dict) or f"{kind}:{serial}" not in answers:
        return
    try:
        layout.write_record(m, record | {"replace": {k: v for k, v in answers.items() if k != f"{kind}:{serial}"}})
    except OSError as e:
        LOG.warning(f"the used yes for {serial} wasn't cleared: {e}")
