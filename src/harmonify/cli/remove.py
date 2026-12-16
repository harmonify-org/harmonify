"""harmonify remove <name or folder>: deletes one migration (its folder and its entry) after asking, default No; a
missing or unavailable one is only forgotten. Refused outside a terminal, while any migration runs (a run under
another settings folder by the migration's own run lock) and while another tool-using command holds the shared lock.

A migration last run under another settings folder may still have leftover units of that folder's namespace: remove
can't end them; they end at that folder's next start, or at logout."""

from __future__ import annotations

import os

from harmonify import config, signing, terminal
from harmonify.ai import backend as ai
from harmonify.ai import session_log
from harmonify.cli import migrations
from harmonify.messages import t
from harmonify.migration import finish, index, records, secrets
from harmonify.migration.index import Entry, View
from harmonify.migration.layout import Migration
from harmonify.system import files, processes
from harmonify.terminal import blocks

GONE = ("missing", "unavailable")  # only forgotten: there is no folder to delete


def _writable() -> None:
    """remove writes the index and takes locks in the settings folder: a read-only one is refused before anything
    changes, never after the folder is deleted."""
    top = config.config_dir()
    for p in (top, top / "locks"):
        if p.exists() and not files.writable(p):
            raise config.ConfigError.keyed("folders.unwritable", path=p)


def _project(m: Migration) -> bool:
    """A migrated HarmonyOS project worth a warning: at least one round ran and the project (at the top once finished,
    finish.project_dir) has something in it (a folder that can't be read counts). A just-made migration holds only
    the template: no warning."""
    if not any(r.get("type") == "round" for r in records.read(m)):
        return False
    try:
        with os.scandir(finish.project_dir(m)) as it:
            return any(True for _ in it)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _ask(v: View) -> bool:
    """The question for `v`'s state, with what it deletes and loses as warnings under it; True to go on. Default No,
    no timeout; Esc keeps it too."""
    name, folder = v.entry.name, terminal.short_path(v.entry.folder)
    yes = t("remove.yes_forget")
    if v.state == "missing":
        left = os.path.lexists(index.leftover(v.entry))
        warn = [t("remove.leftover", name=name) if left else t("remove.missing", name=name, path=folder)]
        question = t("remove.confirm_forget", name=name)
    elif v.state == "unavailable":
        warn, question = [t("remove.unavailable", name=name, path=folder)], t("remove.gone_for_good", name=name)
    else:
        m = Migration(v.entry.folder)
        warn, question, yes = [t("remove.will_delete", path=folder)], t("remove.confirm", name=name), t("remove.yes")
        if _project(m):  # whatever the state: a worked-on copy may read duplicate or newer
            project, top = finish.project_dir(m), finish.target(m)
            if lost := v.state == "stopped" and project == m.work / "migrated":
                warn.append(t("remove.progress_lost"))
            if top.is_dir():  # a finished one's, where the user may have changed it; a fix keeps it there
                warn.append(t("remove.done_warning", path=terminal.short_path(top)))
            elif not lost:
                warn.append(t("remove.done_warning", path=terminal.short_path(project)))
        if places := secrets.where_typed(m):
            warn.append(t("remove.account_where", where=secrets.where_text(places)))
    return bool(terminal.confirm(question, default=False, warn=[blocks._breaks(w, ()) for w in warn], yes=yes))


def remove(entry: Entry, v: View) -> None:
    """Below the question: deletes it, or only forgets a missing or unavailable one."""
    index.delete(entry, folder=v.state not in GONE)
    blocks.say(t("remove.forgotten" if v.state in GONE else "remove.removed", name=entry.name))


def run(args: list[str]) -> int:
    if len(args) != 1 or not args[0]:  # "": would pick among every migration
        blocks.say(t("remove.usage"), err=True)
        return 2
    terminal.require_terminal("remove")
    _writable()
    try:
        return _remove(args[0])
    except config.ConfigError as e:
        if e.key == "lock.migration_running":  # any migration, this one or another, of any settings folder
            raise config.ConfigError.keyed("remove.running", running=e.params["name"]) from None
        raise


def _remove(arg: str) -> int:
    with index.shared(f"remove {arg}"):
        entry = migrations.pick(arg, "remove")
        v = index.view(entry)
        if v.state in ("running", "waiting", "answer"):  # its run lock is held (a run; any settings folder)
            raise config.ConfigError.keyed("lock.migration_running", name=entry.name)
        if not _ask(v):  # No or Esc: not done, as Esc in the pick list
            blocks.say(t("remove.kept"))
            return 1
        if v.state not in GONE:
            # no run of this settings folder is alive under the shared lock: a killed run's leftover units are ended
            # before they could write into the folder being deleted
            processes.sweep_namespace()
            # a session harmonify was closed during: its AI tool's log out of the customer's folder, gone with it;
            # under its run lock, waited for as index.delete does (a report rebuild holds it a moment); a run from
            # another settings folder: skipped, and index.delete refuses
            session_log.sweep([entry.folder], ai.every(), wait=1)
        remove(entry, v)
        try:
            signing.sweep_retired()  # the signing files only it still used go, with their passwords
        except (SystemExit, OSError) as e:  # the signing lock busy: the next sweep deletes them; the remove worked
            signing.LOG.warning(f"retired signing files not swept after removing {entry.name}: {e}")
    return 0
