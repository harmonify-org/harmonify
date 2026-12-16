"""The user's signing files in a finished project: `write` adds a signing config to the delivered project, so it
builds and runs in DevEco Studio as it is, and `drop` takes it out again when a fix run gives the project back to the
AI. Only on the user's yes and only after the last AI session. The config points to harmonify's copies in the settings
folder, which the AI can't read: no key file and no plain password is ever in the project."""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path

from harmonify import config, signing
from harmonify.migration import index, layout, log, records
from harmonify.migration.layout import Migration
from harmonify.system import files
from harmonify.toolchain import json5

LOG = log.logger("finish")
FILE = "build-profile.json5"
TMP = "build-profile-tmp-"  # a write killed before its rename leaves one: removed by the next


def _newest(m: Migration) -> dict:
    return next((r for r in reversed(records.read(m)) if r.get("type") == "project-signing"), {})


def written(m: Migration) -> bool:
    """Whether the project has the config harmonify wrote, by the newest record."""
    return _newest(m).get("written") is True


def _text(top: Path) -> str | None:
    """build-profile.json5's text, or None: a link (never read or written through), missing, or not UTF-8."""
    profile = top / FILE
    try:
        if files.is_link(profile) or not profile.is_file():
            return None
        return profile.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _replace(top: Path, text: str) -> None:
    """A new regular file in build-profile.json5's place, with its mode and the owner's write permission."""
    profile = top / FILE
    for stale in top.glob(f"{TMP}*.json5"):
        with contextlib.suppress(OSError):  # e.g. a folder of that name: not ours to remove
            stale.unlink()
    mode = stat.S_IMODE(os.stat(profile).st_mode) | stat.S_IWUSR
    if os.name == "nt":
        os.chmod(profile, stat.S_IWRITE | stat.S_IREAD)  # Windows replaces no read-only file
    files.atomic_write(profile, text.encode("utf-8"), mode=mode, prefix=TMP, suffix=".json5")


def _home() -> str:
    """Where a config harmonify wrote points: its signing folder. A config pointing anywhere else is the user's."""
    return signing.signing_dir().as_posix() + "/"


def _mark(m: Migration, record: dict[str, object]) -> None:
    if record.get("project_signing") != "1":  # over "own" too: the project now points to harmonify's copies
        layout.write_record(m, record := record | {"project_signing": "1"})
        index.add(m, record)


def _write(m: Migration, top: Path) -> str:
    """Why the project has no config of harmonify's, or "" when it has."""
    if "project_signing" not in config.SETTINGS:  # Linux: no DevEco Studio
        return "not-offered"
    record = layout.open(m.folder)[1]
    again = _newest(m).get("why") == "fix-run"  # a fix run took it out: back in, whatever the setting says by now
    if not again and (answer := config.value("project_signing")) != "on":
        return "off" if answer == "off" else "not-asked"
    if (text := _text(top)) is None or (without := json5.drop_signing_under(text, _home())) is None:
        return "unreadable"
    if without != text:  # there already: a finish repeated after the write
        _mark(m, record)
        return ""
    if not again and json5.has_signing(text):  # the user's or the AI's own: left alone
        return "own-config"
    run = record.get("run")
    ids = run.get("signing") if isinstance(run, dict) else None
    kid, pid = (ids.get("key"), ids.get("profile")) if isinstance(ids, dict) else (None, None)
    if not (isinstance(kid, str) and isinstance(pid, str) and signing.ID.fullmatch(kid) and signing.ID.fullmatch(pid)):
        return "signing"
    try:
        material = signing.deveco_material(kid, pid)
    except (signing.SigningSetupError, ValueError, OSError, SystemExit) as e:  # SystemExit: the signing lock is busy
        LOG.warning(f"the signing files couldn't be prepared for the project: {type(e).__name__}")
        return "signing"
    if (new := json5.add_signing(text, material)) is None:  # e.g. a config named default the user put in its place
        return "own-config" if json5.has_signing(text) else "unreadable"
    _replace(top, new)
    _mark(m, record)  # after the file: a write that failed leaves no project to write to again or keep files for
    return ""


def write(m: Migration, top: Path) -> None:
    """The finish's last part: the signing config in the project at `top`, when the user asked for it and it can be
    done. Never raises: the project is delivered either way, and the record says which."""
    try:
        why = _write(m, top)
    except (Exception, SystemExit) as e:  # never a reason to fail a finished migration (SystemExit: a ConfigError)
        LOG.warning(f"the signing config wasn't written: {type(e).__name__}: {e}")
        why = "os"
    records.append(m, "project-signing", sync=True, written=not why, why=why)
    LOG.info(f"signing config in the project: {'written' if not why else why}")


def _unreadable(project: Path) -> config.ConfigError:
    return config.ConfigError.keyed("migrate.fix_profile_unreadable", file=project / FILE)


def refuse_unreadable(m: Migration, top: Path) -> None:
    """Before a fix run moves the project at `top` back to the AI: raises ConfigError when harmonify's config can't
    be taken out of it (a build-profile.json5 that isn't a regular file readable as JSON5), while the user can still
    reach the file."""
    if written(m) and os.path.lexists(top / FILE) and (
            (text := _text(top)) is None or json5.drop_signing_under(text, _home()) is None):
        raise _unreadable(top)


def drop(m: Migration, project: Path) -> None:
    """At every start of a fix run, before the AI gets `project`: the config that points into harmonify's signing
    folder out, whatever the records say (a write whose record was lost is taken out too). ConfigError when the
    records say the config is there and the file can't be read: the AI never starts on it."""
    for stale in project.glob(f"{TMP}*.json5"):
        if stale.is_symlink() or not stale.is_dir():  # a folder of that name is none of harmonify's
            stale.unlink()
    was = written(m)
    text = _text(project)
    new = None if text is None else json5.drop_signing_under(text, _home())
    if new is None and was and os.path.lexists(project / FILE):
        raise _unreadable(project)  # else not readable and the AI's own by now, or no file at all
    taken = new is not None and new != text
    if taken or was:  # the record first: a stop between the two never leaves a claim the project doesn't back
        records.append(m, "project-signing", sync=True, written=False, why="fix-run" if taken else "removed")
    if taken:
        _replace(project, new)
