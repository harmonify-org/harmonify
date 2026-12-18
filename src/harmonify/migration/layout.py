"""One migration's folder: <migrations_dir>/<App>_<YYYYMMDD-HHMMSS>/ with the report at the top and harmonify's
internals in harmonify-data/ (the agent's work/ and harmonify's records/). The only place that knows the layout."""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from harmonify import config, messages
from harmonify.migration.git_history import PREFIX
from harmonify.system import files

# the newest this version reads: a migration whose issues were opened by `harmonify chat` (an older version stops on
# a step it doesn't know; 4: one into the customer's own HarmonyOS project, which it would build by the template's
# rules; 3: a root Swift Playgrounds app's, OWN_NAME), which an older version must refuse
FORMAT = 5
OWN_PROJECT_FORMAT = 4  # what a migration into the customer's own project writes
OWN_NAME_FORMAT = 3  # what a root Swift Playgrounds app's migration writes: the versions that know OWN_NAME open it
OPEN_FORMAT = 2  # what every other new migration writes, so an older version still opens it
DATA = "harmonify-data"
REPORT = "MIGRATION-REPORT.html"
NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")  # ASCII only: hvigor refuses non-ASCII project paths
NAME_MAX = 40  # the room left under migrations_dir (claude_safe(migrations_dir, room=80))
COPY = "project"  # in build-copy/: a project at its repository's top, when it has a Git history
# in records/: the name of a Swift Playgrounds app's own folder (X.swiftpm) at the project's root, used for its
# build copy, as Xcode builds the .app only in a folder so named
OWN_NAME = "build-copy-name"


@dataclass(frozen=True)
class Migration:
    folder: Path  # resolved

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def data(self) -> Path:
        return self.folder / DATA

    @property
    def work(self) -> Path:
        """The agent's folder: GOAL.md, JOURNAL.md, hmfy, source/, migrated/, screenshots/."""
        return self.data / "work"

    @property
    def original(self) -> Path:
        """The project as the migration started, untouched and read-only, its key files included: work/source is made
        from it. Deleted at done."""
        return self.data / "original"

    @property
    def build_root(self) -> Path:
        """build-copy/: the build copy and, above a project in a sub-folder of its Git repository, that repository's
        folders on its way. Deleted at done."""
        return self.data / "build-copy"

    @property
    def build_copy(self) -> Path:
        """What the source build uses. With a Git history it sits below build_root, so the build's .git is outside the
        folder the build-fix agent's commands write, at the sub-folder's own path in the repository (so git and JGit
        compare its files as the repository holds them). Deleted at done."""
        own = self._own_name()
        try:
            prefix = Path((self.history / PREFIX).read_text(encoding="utf-8"))
        except (OSError, UnicodeError):  # no history
            return self.build_root / own
        if prefix.is_absolute() or ".." in prefix.parts:
            return self.build_root / own
        return self.build_root / (prefix if prefix.parts else Path(own or COPY))

    def _own_name(self) -> str:
        try:
            name = os.fsdecode((self.records / OWN_NAME).read_bytes())
        except OSError:
            return ""
        return name if name.endswith(".swiftpm") and Path(name).name == name else ""

    @property
    def git_tree(self) -> Path:
        """The build copy's Git work tree: build_root, shaped like the repository, for a project in a sub-folder of it;
        the build copy itself for one at its top."""
        try:  # the saved prefix decides, never the copy's name: a project in repo/project is a sub-folder project
            prefix = (self.history / PREFIX).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return self.build_copy
        return self.build_root if prefix else self.build_copy

    @property
    def history(self) -> Path:
        """The project's Git history without file contents, for a build script that runs git. Missing when the project
        is no Git repository. Deleted at done."""
        return self.data / "git"

    @property
    def inventory(self) -> Path:
        """The independent feature list's read-only sessions' folder: their goal file, schema, answers, temp and Codex
        state folders and Claude settings file."""
        return self.data / "inventory"

    @property
    def records(self) -> Path:
        """harmonify's own: the record, run.jsonl, the sessions' streams, the log. Outside the agent's Read(./**)."""
        return self.data / "records"

    @property
    def sessions(self) -> Path:
        return self.records / "sessions"

    @property
    def logs(self) -> Path:
        """harmonify's log, harmonify-NNN.log."""
        return self.records / "logs"

    @property
    def record_file(self) -> Path:
        return self.records / "migration.json"

    @property
    def run_lock(self) -> Path:
        """The one name every taker and prober of this migration's run lock uses. In the migration, so every harmonify
        sees it whatever its settings folder, a moved folder keeps it and a copy gets a free one."""
        return self.records / "run.lock"

    @property
    def report(self) -> Path:
        return self.folder / REPORT


@contextlib.contextmanager
def take_run_lock(m: Migration, what: str, wait: float, shared: bool = False) -> Iterator[int]:
    """The migration's run lock; everything takes it only through this. The report rebuild takes it `shared`, so
    status never calls a rebuild running. A migration deleted while this waited is refused, and its folders are never
    made again."""
    from harmonify.agent.hmfy.locks import lock

    with contextlib.ExitStack() as stack:
        try:
            # no folder made: a missing records/ is a deleted migration, never brought back
            fd = stack.enter_context(lock(m.run_lock, what, wait, make_folder=False, shared=shared))
            here = os.stat(m.run_lock, follow_symlinks=False)
        except FileNotFoundError:  # records/ is gone: lock()'s open, or the stat after the wait
            raise config.ConfigError.keyed("layout.deleted", path=m.folder) from None
        locked = os.fstat(fd)
        if (here.st_dev, here.st_ino) != (locked.st_dev, locked.st_ino):
            raise config.ConfigError.keyed("layout.deleted", path=m.folder)
        yield fd


def folder_name(candidates: Sequence[str], when: datetime) -> str:
    """`<App>_<YYYYMMDD-HHMMSS>`: the first candidate that keeps at least 2 characters once cut down to ASCII letters,
    digits, - and _ and then to NAME_MAX characters, else `App`; `when` in local time."""
    app = next((s for c in candidates if len(s := NAME_CHARS.sub("", c)[:NAME_MAX]) >= 2), "App")
    return f"{app}_{when:%Y%m%d-%H%M%S}"


def _pattern_char(s: str) -> bool:
    """A character Claude Code's rules on the migration's folders would read as a pattern (( and ) stay literal)."""
    return any(c in config.RULE_CHARS and c not in "()" for c in s)


def bad_name(folder: Path) -> bool:
    """A migration folder whose name holds a control or bidi/format character, or whose real path holds a pattern
    character (_pattern_char) after its drive, which Windows may write with a ?: harmonify never makes one, so it
    came from a rename, a move or someone else's folder. It stays listed but is not opened until renamed or moved."""
    real = Path(os.path.realpath(folder))
    return messages.UNPRINTABLE.search(folder.name) is not None or _pattern_char("".join(real.parts[1:]))


def open(folder: Path) -> tuple[Migration, dict[str, object]]:
    """The migration in `folder` and its record. Only reads: a refused folder is never changed. Its
    harmonify-data/work folder (the one the report names for hmfy install) opens its migration too."""
    m = Migration(Path(os.path.realpath(folder)))  # realpath: resolve() raises on a link loop on Python 3.12
    up = Migration(m.folder.parents[1]) if len(m.folder.parts) > 2 else m
    if m.name == "work" and m.folder.parent.name == DATA and os.path.lexists(up.record_file):
        m = up
    try:
        record = config._load(m.record_file)  # non-blocking, regular files only: a FIFO can't hang it
    except config.ConfigError:  # unreadable or not an object
        record = {}
    fmt = record.get("format")
    if type(fmt) is not int:  # missing, or 2.0, 1e400, true, "2": not a record any harmonify wrote
        old = not os.path.lexists(m.data) and any(os.path.lexists(m.folder / n)
                                                  for n in ("JOURNAL.md", "sessions", "hmfy.json"))
        raise config.ConfigError.keyed("layout.old" if old else "layout.not_migration", path=m.folder)
    if fmt > FORMAT:
        raise config.ConfigError.keyed("layout.newer", name=m.name, version=record.get("harmonify", "?"))
    if bad_name(m.folder):  # a migration's only: a project folder of that name still starts one
        raise config.ConfigError.keyed("layout.bad_name", path=m.folder)
    return m, record


def write_record(m: Migration, record: dict[str, object]) -> None:
    """Replaces records/migration.json atomically. Called while the migration is being made, or under its run lock."""
    for stale in m.records.glob("migration-tmp-*.json"):  # left by a writer killed mid-write
        try:
            files.unlink_beneath(m.data, f"records/{stale.name}")  # under a run, through the pinned harmonify-data/
        except OSError:  # e.g. a folder of that name: not ours to remove
            pass
    # ASCII escapes: a source project path that isn't UTF-8 (a surrogate escape) round-trips as the same bytes
    files.atomic_write(m.record_file, (json.dumps(record, indent=2) + "\n").encode(), mode=0o600,
                       prefix="migration-tmp-", suffix=".json")
