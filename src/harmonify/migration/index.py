"""Every migration harmonify made or was shown (migrations.json), each one's state read from its own records and run
lock, and the shared lock: one tool-using harmonify command at a time. Written under config.lock, read without one (an
atomic replace means a reader sees a whole file); each read heals it from a scan of the migrations folder."""

from __future__ import annotations

import contextlib
import errno
import functools
import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from harmonify import config
from harmonify.agent.hmfy import locks
from harmonify.android.project import UNSUPPORTED, Variant
from harmonify.migration import layout, pause, records, secrets
from harmonify.migration.layout import Migration
from harmonify.system import files, host, secret_store

INDEX = "migrations.json"
FORMAT = 1  # of migrations.json

State = Literal["running", "waiting", "answer", "stopped", "done", "missing", "unavailable", "duplicate", "newer"]
Where = Literal["here", "missing", "unavailable"]


DONE = ("done", "no-progress", "final-build-failed")  # run-end reasons of a done migration (finish.ENDINGS)

# refreshed from the record at every add or scan; "" = unknown. The last two are run.signing's: the signing files
# a migration uses still count while its folder is out of reach (signing.sweep_retired)
FIELDS = ("project", "app_id", "module", "variant", "fingerprint", "signing_key", "profile", "project_signing")
# a settings folder harmonify can't write to (on macOS also its privacy setting): reading the index still works
UNWRITABLE = ("folders.unwritable", "privacy.folder_write.macos")


@dataclass(frozen=True)
class Entry:
    id: str
    folder: Path
    app: str
    created: str  # UTC ISO, from the record
    project: str = ""  # the project folder or zip it was made from
    app_id: str = ""
    module: str = ""
    variant: str = ""
    fingerprint: str = ""  # of the project when the migration was made (rules.decide)
    signing_key: str = ""  # the key and profile ids it signs with
    profile: str = ""
    # "1": its finished project points to those signing files; "own": they are its HarmonyOS project's own, never a
    # default. The sweep keeps them either way
    project_signing: str = ""
    # after every FIELDS one: _entry fills those by position
    tools: tuple[str, ...] = ()  # the tool folders it uses (run.tools): counted even when its drive is unplugged

    @property
    def name(self) -> str:
        return self.folder.name


@dataclass(frozen=True)
class View:
    entry: Entry
    state: State
    # stopped: the reason (cap, ..., interrupted, not-started); done: finished, no-progress or final-build-failed;
    # waiting: the pause's cause; newer: its version
    detail: str = ""
    since: datetime | None = None  # running and waiting: the run's start
    runs: list[dict] = field(default_factory=list)  # the run records, for status
    twin: Path | None = None  # the other copy's folder: duplicate, and running with a copy


def _path() -> Path:
    return config.config_path() / INDEX


def _unreadable(error: object) -> config.ConfigError:
    try:
        folder = config.migrations_path()
    except config.ConfigError:  # a broken config.json: name the default
        folder = config.default_migrations_dir()
    return config.ConfigError.keyed("index.unreadable", path=_path(), error=error, folder=folder)


def _read() -> dict[str, object]:
    """migrations.json ({} when missing); index.unreadable when it can't be read or isn't harmonify's index, which
    writers then refuse to overwrite."""
    try:
        data = config._load(_path())  # non-blocking, regular files only
    except config.ConfigError as e:
        raise _unreadable(e.params.get("error", "not an object")) from None
    entries = data.setdefault("migrations", [])
    if not (isinstance(entries, list) and all(
            isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] and isinstance(e.get("folder"), str)
            and os.path.isabs(e["folder"]) and "\0" not in e["folder"] for e in entries)):  # \0: no path can hold it
        raise _unreadable("not a list of migrations")
    return data


def _record(folder: Path) -> dict[str, object] | None:
    """The migration record in `folder`, or None: unreadable, or not one harmonify wrote (an int format and an id)."""
    try:
        r = config._load(Migration(folder).record_file)
    except config.ConfigError:
        return None
    return r if type(r.get("format")) is int and isinstance(r.get("id"), str) and r["id"] else None


def _where(folder: Path) -> Where:
    try:
        os.stat(folder)
        return "here"
    except FileNotFoundError:
        try:
            os.stat(folder.parent)
            return "missing"
        except OSError:  # the drive or a folder above it is gone
            return "unavailable"
    except OSError:  # EIO, EACCES, ENOTDIR: can't tell
        return "unavailable"


Probe = Callable[[str], tuple[Where, dict[str, object] | None]]


def _prober() -> Probe:
    """Where each folder is and its record, looked at once per read."""
    @functools.cache
    def probe(folder: str) -> tuple[Where, dict[str, object] | None]:
        where = _where(Path(folder))
        return where, _record(Path(folder)) if where == "here" else None
    return probe


def _gone(probe: Probe, e: dict) -> bool:
    """The folder is gone from a parent that exists, or holds no record of this id. An unplugged drive may come back,
    so an unavailable entry is never taken over."""
    where, rec = probe(e["folder"])
    return where == "missing" or (where == "here" and (rec is None or rec["id"] != e["id"]))


def _holds(probe: Probe, e: dict) -> bool:
    where, rec = probe(e["folder"])
    return where == "here" and rec is not None and rec["id"] == e["id"]


def _scan() -> list[tuple[str, dict[str, object]]]:
    """(folder, record) of every migration one level down in the current migrations folder. Hidden folders, links and
    folders without a record (old layouts) are skipped."""
    try:
        # resolved, as the scaffold and the loop name folders; as the file system names it, as add() stores them
        top = str(host.canonical(config.migrations_path()))
        names = sorted(d.name for d in os.scandir(top)
                       if not d.name.startswith(".") and d.is_dir(follow_symlinks=False))
    except (OSError, config.ConfigError):  # no migrations folder yet, or a broken config: nothing to scan
        return []
    return [(f, r) for n in names if (r := _record(Path(f := os.path.join(top, n)))) is not None]


def _add(raw: list[dict], folder: str, record: dict[str, object], probe: Probe) -> dict:
    """The entry for `folder` holding `record`: the one of this folder and id; else the entry of this id whose folder
    is gone (a move); else a new one. An entry of another id on this folder is left for _one_per_folder: in a swap of
    two folders it is moved by the other folder's turn."""
    e = next((e for e in raw if host.fold(e["folder"]) == host.fold(folder) and e["id"] == record["id"]), None) or next(
        (e for e in raw if e["id"] == record["id"] and _gone(probe, e)), None)
    if e is None:
        e = {"id": record["id"], "folder": folder, "app": str(record.get("app", "")),
             "created": str(record.get("created", ""))}
        raw.append(e)
    e["folder"] = folder
    run = record.get("run") if isinstance(record.get("run"), dict) else {}
    signing = run.get("signing") if isinstance(run.get("signing"), dict) else {}  # type: ignore[union-attr]
    values = record | {"signing_key": signing.get("key"), "profile": signing.get("profile")}
    for k in FIELDS:  # what the rules and the signing sweep need when the folder is out of reach
        if isinstance(v := values.get(k), str) and v:
            e[k] = v
        else:
            e.pop(k, None)
    run = record.get("run")
    tools = run.get("tools") if isinstance(run, dict) else None
    if isinstance(tools, list) and tools and all(isinstance(p, str) for p in tools):
        e["tools"] = tools
    else:
        e.pop("tools", None)
    return e


def _one_per_folder(raw: list[dict], folder: str, id: str) -> None:
    """Drops every other entry on `folder`, which holds `id`'s record: theirs is gone from there (deleted, and this
    one moved in). Never two entries on one path."""
    kept = False
    out = []
    for e in raw:
        if host.fold(e["folder"]) == host.fold(folder):
            if e["id"] != id or kept:
                continue
            kept = True
        out.append(e)
    raw[:] = out


def _heal(raw: list[dict], found: list[tuple[str, dict[str, object]]], probe: Probe) -> bool:
    """Adds the scanned folders and drops ghosts, in place; whether anything changed."""
    before = json.dumps(raw)
    for folder, record in found:
        _add(raw, folder, record, probe)
    for folder, record in found:  # after every move: a swap moves both entries first
        _one_per_folder(raw, folder, record["id"])  # type: ignore[arg-type]
    # a ghost: gone, while its migration lives on in another entry's folder (a copy whose original was deleted)
    raw[:] = [e for e in raw if not (_gone(probe, e) and any(o is not e and o["id"] == e["id"] and _holds(probe, o)
                                                              for o in raw))]
    return json.dumps(raw) != before


def _entry(e: dict) -> Entry:
    tools = e.get("tools")
    return Entry(e["id"], Path(e["folder"]), str(e.get("app", "")), str(e.get("created", "")),
                 *(str(e.get(k, "")) for k in FIELDS),
                 tools=tuple(tools) if isinstance(tools, list) and all(isinstance(p, str) for p in tools) else ())


def _newest_first(raw: list[dict]) -> list[Entry]:
    return sorted(map(_entry, raw), key=lambda e: e.created, reverse=True)


@contextlib.contextmanager
def _writing(wait: float = 10) -> Iterator[list[dict]]:
    """The index's entries, re-read under config.lock and saved on exit when changed. Never called with config.lock
    held (config's own refusal leaves it first): a second flock from the same process would block on itself."""
    with locks.lock(config.lock_file("config.lock"), "migrations list", wait):
        path = _path()
        for stale in path.parent.glob("migrations-tmp-*.json"):  # left by a writer killed mid-write
            with contextlib.suppress(OSError):  # e.g. a folder of that name: not ours to remove
                stale.unlink()
        data = _read()
        raw: list[dict] = data["migrations"]  # type: ignore[assignment]  # checked by _read
        before = json.dumps(raw)
        yield raw
        if json.dumps(raw) != before:
            data.setdefault("format", FORMAT)  # unknown keys and fields stay: an older harmonify drops nothing
            # no leading dot and .json: the agent's Read(<cfg>/*.json) deny covers the temp file too. ASCII escapes: a
            # folder name that isn't UTF-8 (a surrogate escape) round-trips as the same bytes
            files.atomic_write(path, (json.dumps(data, indent=2) + "\n").encode(), mode=0o600,
                               prefix="migrations-tmp-", suffix=".json")


def entries(save: bool = True) -> list[Entry]:
    """The index healed (scanned folders added, ghosts dropped), newest first. With `save`, the healing is saved
    under config.lock when the config folder already exists; when the lock is busy for 2 s, not this time."""
    raw: list[dict] = _read()["migrations"]  # type: ignore[assignment]
    found = _scan()
    if _heal(raw, found, _prober()) and save and config.config_path().is_dir():  # reading never creates it
        try:
            with _writing(wait=2) as fresh:
                # the scan ran without the lock: a folder removed since then is not brought back
                _heal(fresh, [(f, r) for f, r in found if (now := _record(Path(f))) and now["id"] == r["id"]],
                      _prober())
        except OSError:  # a full disk or a read-only settings folder: reading still works, saved by a later read
            pass
        except SystemExit as e:  # the lock's BUSY, or no locks/ to make in a read-only settings folder: likewise
            if isinstance(e, config.ConfigError) and e.key not in UNWRITABLE:
                raise
    return _newest_first(raw)


def add(m: Migration, record: dict[str, object]) -> Entry:
    """Registers `m`: migrate at every start, after the migration is made or opened. Already indexed by folder: that
    entry; the id of an entry whose folder is gone: moved here; else appended."""
    if not (isinstance(record.get("id"), str) and record["id"]):
        raise config.ConfigError.keyed("layout.not_migration", path=m.folder)
    with _writing() as raw:
        e = _add(raw, str(host.canonical(m.folder) if sys.platform == "darwin" else m.folder), record, _prober())
        _one_per_folder(raw, e["folder"], e["id"])
        return _entry(e)


def forget(entry: Entry) -> None:
    """Drops that folder's entry only."""
    with _writing() as raw:
        raw[:] = [e for e in raw if e["folder"] != str(entry.folder)]


def leftover(entry: Entry) -> Path:
    """Where a remove renames the folder before deleting it; one killed midway leaves it there."""
    return entry.folder.parent / f".{entry.name}.removing"


def delete(entry: Entry, *, folder: bool = True) -> None:
    """Deletes the migration's folder, then its entry; `folder=False` only forgets it (a folder that came back
    meanwhile stays), after deleting its leftover. A remove killed midway is finished by the next one. Never deletes a
    folder that no longer holds this entry's migration, nor through a link; its password-store entries go after the
    folder unless a copy shares its id. The caller holds the shared lock."""
    tomb = leftover(entry)
    with contextlib.ExitStack() as stack:
        if folder:
            try:  # for the whole delete; wait: a status probe holds it for microseconds
                stack.enter_context(layout.take_run_lock(Migration(entry.folder), "remove", wait=1))
            except SystemExit as e:
                if isinstance(e, config.ConfigError):  # layout.deleted: gone while this waited
                    raise
                # running under another settings folder: this one's shared lock rules out its own runs
                raise config.ConfigError.keyed("lock.migration_running", name=entry.name) from None
            rec = _record(entry.folder)  # again, after the question
            if rec is None or rec["id"] != entry.id:
                raise config.ConfigError.keyed("remove.not_this", path=entry.folder, name=entry.name)
        try:
            if os.path.lexists(tomb):  # an earlier remove's leftover; False where the drive is gone
                files.remove_tree(tomb)
            if folder and os.name == "nt":
                _delete_in_place(entry.folder)
            elif folder:
                os.rename(entry.folder, tomb)  # gone from view at once; the held run.lock moves with it
                files.remove_tree(tomb)
            elif os.name == "nt" and _lock_only(entry.folder):
                files.remove_tree(entry.folder)
            if os.path.lexists(tomb):  # never forget an entry whose leftover is still there
                raise OSError(errno.ENOTEMPTY, "still there", str(tomb))
        except OSError as e:
            where = e.filename if isinstance(e.filename, str) and os.path.isabs(e.filename) else tomb
            if e.errno == errno.EXDEV:  # no permission fix helps a mount
                raise config.ConfigError.keyed("remove.mounted", name=entry.name, path=where) from None
            if getattr(e, "winerror", None) in files.BUSY:  # Windows: another program or window has it open
                raise config.ConfigError.keyed("remove.in_use", name=entry.name, path=where) from None
            raise config.ConfigError.keyed("remove.partly", name=entry.name, path=where) from None
        # its secrets go with it, unless another copy of it still needs them; a store that can't be reached keeps the
        # entry (shown missing), so the next remove deletes them
        if not any(e.id == entry.id and e.folder != entry.folder for e in entries(save=False)):
            try:
                secrets.forget(entry.id)
            except secret_store.SecretStoreError as e:
                raise config.ConfigError.keyed("remove.secrets_failed", name=entry.name, error=e) from None
        try:
            forget(entry)
        except OSError as e:  # a full or read-only settings disk: the entry stays, shown missing; a later remove forgets it
            raise config.unwritable(_path(), e) from None


def _delete_in_place(folder: Path) -> None:
    """Windows can't rename a folder while a file inside is open (the held run.lock), so the migration is deleted
    where it is: records/ last, migration.json then run.lock, so a remove killed midway still holds the migration or
    only the lock (_lock_only). A link in the folder's place goes itself."""
    if files.is_link(folder):
        return files.remove_tree(folder)
    records = Path(layout.DATA, "records")
    for inside, keep in ((Path(), (layout.DATA,)), (Path(layout.DATA), ("records",)),
                         (records, ("migration.json", "run.lock"))):
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
            for name in os.listdir(folder / inside):
                if name not in keep:
                    files.remove_tree(folder, str(inside / name))
    # NTFS frees a deleted name at once (POSIX delete semantics), so the held run.lock goes and records/ empties
    for rel in (records / "migration.json", records / "run.lock", records, Path(layout.DATA)):
        files.remove_tree(folder, str(rel))
    files.remove_tree(folder)


def _lock_only(folder: Path) -> bool:
    """What a Windows remove killed (or stopped by a busy folder) after migration.json leaves: the folder holding only
    harmonify-data/records/run.lock that no one holds, or any shorter part of that chain down to the empty folder."""
    where = folder
    try:
        for names in ([layout.DATA], ["records"], ["run.lock"]):
            got = os.listdir(where)
            if not got:
                return True
            if got != names:
                return False
            where = where / names[0]
    except OSError:
        return False
    return where.is_file() and locks.held(where) is None


def _twin(entry: Entry, all_: list[Entry], probe: Probe) -> Path | None:
    for o in all_:
        if o.id == entry.id and host.fold(o.folder) != host.fold(entry.folder) and _holds(probe, {"id": o.id, "folder": str(o.folder)}):
            return o.folder
    return None


def twin(entry: Entry) -> Path | None:
    """The folder of another existing copy of this migration, else None."""
    return _twin(entry, entries(), _prober())


def _time(r: dict) -> datetime | None:
    """A record's UTC time; None when unreadable, or so near year 1 or 9999 that the local time zone can't show it
    (Windows' clock shows nothing before 1970: an OSError there)."""
    try:
        d = datetime.strptime(str(r.get("t")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        d.astimezone()
        return d
    except (ValueError, OverflowError, OSError):
        return None


def _view(entry: Entry, all_: list[Entry], probe: Probe) -> View:
    where, rec = probe(str(entry.folder))
    if where != "here":
        return View(entry, where)
    if rec is None or rec["id"] != entry.id:
        return View(entry, "missing")
    if rec["format"] > layout.FORMAT:  # type: ignore[operator]  # an int: checked by _record
        return View(entry, "newer", str(rec.get("harmonify", "?")))
    m = Migration(entry.folder)
    runs = records.read(m)
    starts = [i for i, r in enumerate(runs) if r.get("type") == "run-start"]
    other = _twin(entry, all_, probe)
    if locks.held(m.run_lock) is not None:  # only the lock says running (or waiting: a pause without its resume)
        since = _time(runs[starts[-1]]) if starts else None
        if (p := pause.opened(m, runs)) is not None:  # a question asked in the run's window, or a wait
            return View(entry, "answer" if p.get("answer") is True else "waiting", str(p.get("cause", "")), since,
                        runs, other)
        return View(entry, "running", since=since, runs=runs, twin=other)
    if other is not None:
        return View(entry, "duplicate", runs=runs, twin=other)
    if not starts:
        return View(entry, "stopped", "not-started", runs=runs)
    at = next((i for i in range(starts[-1], len(runs)) if runs[i].get("type") == "run-end"), None)
    # killed, or the computer went off (a fix killed before its run started too): the last record's time
    if at is None or any(r.get("type") == "fix" for r in runs[at:]):
        return View(entry, "stopped", "interrupted", _time(runs[-1]), runs)
    end = runs[at]
    if end.get("reason") in DONE:
        return View(entry, "done", "finished" if end.get("reason") == "done" else str(end["reason"]), _time(end), runs)
    return View(entry, "stopped", str(end.get("reason", "")), _time(end), runs)


def views() -> list[View]:
    all_, probe = entries(), _prober()
    return [_view(e, all_, probe) for e in all_]


def view(entry: Entry) -> View:
    return _view(entry, entries(), _prober())


def find(arg: str) -> list[Entry]:
    """An existing migration folder (added if needed); else an entry's stored folder (a missing or unavailable one);
    else a full name, case-insensitive; else the app part (before _YYYYMMDD-HHMMSS) or the record's app,
    case-insensitive: every match, newest first."""
    try:  # as the file system names it: macOS keeps the typed case otherwise, and the index two entries for one
        folder = host.canonical(os.path.expanduser(arg))
    except OSError:  # Windows follows no link that climbs past the drive's top (WinError 4392): no folder there
        folder = Path(os.path.abspath(os.path.expanduser(arg)))
    if (rec := _record(folder)) is not None:
        try:
            return [add(Migration(folder), rec)]
        except (OSError, config.ConfigError) as e:  # a read-only settings folder or a full disk: reading still
            if isinstance(e, config.ConfigError) and e.key not in UNWRITABLE:  # works, unsaved this time
                raise
            return [_entry(_add([], str(folder), rec, _prober()))]
    all_, key = entries(), arg.casefold()
    given = {folder, Path(os.path.abspath(os.path.expanduser(arg)))}  # a gone folder resolves only partly
    if by_path := [e for e in all_ if e.folder in given]:  # a missing or unavailable one, by its stored folder
        return by_path
    if named := [e for e in all_ if e.name.casefold() == key]:
        return named
    return [e for e in all_ if key in (e.name.rpartition("_")[0].casefold(), e.app.casefold())]


def running() -> Entry | None:
    """The entry whose run lock is held. Read-only: never saves and never takes config.lock, so it is safe anywhere
    (config's refusal calls it). None when the index can't be read: the caller then shows the holder line."""
    try:
        all_ = entries(save=False)
    except config.ConfigError:
        return None
    return next((e for e in all_ if locks.held(Migration(e.folder).run_lock) is not None), None)


def same_app(entry: Entry, project: Path | str, variant: Variant) -> bool:
    """Whether `entry` migrates this app: the same module and variant (an unknown one matches), and the same app
    ID when both are known, else the same project folder (or zip). Two projects whose IDs can't be read are never the
    same app through a missing ID."""
    if (entry.module and entry.module != variant.module) or (entry.variant and entry.variant != variant.name):
        return False
    if entry.app_id and variant.app_id:
        return entry.app_id == variant.app_id
    return entry.project == str(project)


def finished(v: View) -> bool:
    """Done, also when it exists twice (a copy shows duplicate before done): a finished migration's work is never
    taken for unfinished (offered for deletion, continued, or the default variant)."""
    return v.state == "done" or v.state == "duplicate" and _ended_done(v.runs)


def _ended_done(runs: list[dict]) -> bool:
    """The last run's end says done (DONE)."""
    starts = [i for i, r in enumerate(runs) if r.get("type") == "run-start"]
    end = next((r for r in runs[starts[-1]:] if r.get("type") == "run-end"), {}) if starts else {}
    return end.get("reason") in DONE


def unfinished_of(project: Path | str, variant: Variant) -> list[View]:
    """This app's migrations that aren't finished, newest first."""
    return [v for v in views() if not finished(v) and same_app(v.entry, project, variant)]


def unfinished_variant(project: Path | str, variants: tuple[Variant, ...]) -> Variant | None:
    """The variant of this project's newest unfinished migration, whatever changed in the project since; None
    when there is none. A watch, TV, car or Mac app's is never one: it doesn't continue (unsupported)."""
    for v in views():
        if not finished(v):
            for var in variants:
                if var.offer in UNSUPPORTED:
                    continue
                if (v.entry.module, v.entry.variant) == (var.module, var.name) and same_app(v.entry, project, var):
                    return var
    return None


def unsupported_unfinished(project: Path | str, variants: tuple[Variant, ...]) -> View | None:
    """This project's newest unfinished migration of a watch, TV, car or Mac app (an older harmonify offered them)."""
    return next((v for v in views() if not finished(v) for var in variants if var.offer in UNSUPPORTED
                 and (v.entry.module, v.entry.variant) == (var.module, var.name) and same_app(v.entry, project, var)),
                None)


@contextlib.contextmanager
def shared(what: str) -> Iterator[None]:
    """The shared lock (~/.harmonify/locks/harmonify.lock) for one tool-using command: migrate (`migrate <name>`),
    remove, install. Held: lock.migration_running naming the running migration, else lock.busy
    with the holder line. wait=1: a probe (config's refusal) holds it for microseconds, never refuses a taker."""
    with contextlib.ExitStack() as stack:
        path = config.lock_file(config.SHARED_LOCK)
        try:
            stack.enter_context(locks.lock(path, what, wait=1))
        except OSError as e:  # a lock file harmonify can't open (mode 000, another owner): keyed, never a traceback
            raise config.unwritable(path, e) from None
        except SystemExit as e:
            if isinstance(e, config.ConfigError):
                raise
            if (r := running()) is not None:
                raise config.ConfigError.keyed("lock.migration_running", name=r.name) from None
            holder = path.read_text(encoding="utf-8", errors="replace").strip() or config.SHARED_LOCK
            raise config.ConfigError.keyed("lock.busy", holder=holder) from None
        yield
