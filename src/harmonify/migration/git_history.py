"""The source repository's metadata snapshot and its build-only Git view. Ordinary file blobs are excluded;
checkout rules and committed link targets are retained. Rounds cannot inspect the saved history or private Git view."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import stat
import struct
import tempfile
import secrets
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, overload

from harmonify.system import env, files, host
from harmonify.system import git as system_git

if TYPE_CHECKING:
    from harmonify.migration.layout import Migration
    from harmonify.system import box

# migration.log's "scaffold" part, without importing it, and box imported where used: the source children (__main__)
# start for every copy, and those imports cost them about 60 ms each on Windows
SCAFFOLD = logging.getLogger("harmonify.scaffold")


# no lazy fetch of a missing object (Git 2.44 and later; an older Git ignores it, and a shallow repository is cloned to
# its own depth, which needs none): a missing file's contents are an error at once, never a fetch
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"}
_SOURCE: dict[str, tuple[Path, Path]] | None = None  # set only inside the source snapshot box
_CONFIG: dict[str, Path] = {}
_PROGRAM: Path | None = None
_RULES: dict[str, dict[str, str]] = {}  # source worktree -> vetted snapshots of its effective rule files
_FACTS: dict[str, tuple[str, bool]] = {}  # source worktree -> its object format and whether it is shallow
_PROBE = False

GIT_MINUTES = 5  # shortcut: one limit per git call, a history slower to clone goes without; progress if one hits it


@overload
def _git(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]: ...
@overload
def _git(*args: str, stdin: bytes) -> subprocess.CompletedProcess[bytes]: ...
def _git(*args: str, stdin: str | bytes | None = None) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
    """git with harmonify's allowed environment: a GIT_DIR or GIT_WORK_TREE of the user's shell never reaches it.
    Text in and out, or bytes in and out when `stdin` is bytes (a pack of objects, a commit as it is)."""
    git = _PROGRAM or git_program()
    if git is None:
        raise FileNotFoundError("no Git found")
    extra = {}
    source = _SOURCE is not None and len(args) >= 3 and args[0] == "-C" and args[1] in _SOURCE
    configuration = source and (args[2] in ("config", "check-attr")
                                or args[2:4] in (("rev-parse", "--short"), ("rev-parse", "--git-path")))
    if source:
        gitdir, index = _SOURCE[args[1]]
        if configuration:
            gitdir = _CONFIG[args[1]]
        args = ("-c", "core.fsmonitor=false", "--git-dir", str(gitdir), "--work-tree", args[1], *args)
        extra = {"GIT_INDEX_FILE": str(index)}
    run = [str(git), *args]
    allowed = env.allowed() | GIT_ENV | ({} if configuration else BOX_GIT_ENV) | extra
    if isinstance(stdin, bytes):
        return subprocess.run(run, env=allowed, input=stdin, capture_output=True,
                              timeout=GIT_MINUTES * 60, check=True)
    return subprocess.run(run, env=allowed, input=stdin,
                          stdin=None if stdin is not None else subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=GIT_MINUTES * 60, check=True)


def _configure(config: Path, settings: Iterable[tuple[str, str]]) -> None:
    """Appends settings to a Git config file in Git's own syntax, where a later value wins. Written here, never one
    `git config` each: a Git start takes about 60 ms on Windows."""
    def quoted(text: str) -> str:
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

    text = "\n"  # a file whose last line has no end
    for name, value in settings:
        section, _, rest = name.partition(".")
        subsection, dot, key = rest.rpartition(".")  # `core..bare` is [core ""], never [core]
        value = quoted(value).replace("\n", "\\n").replace("\t", "\\t")
        text += f"[{section}{' ' + quoted(subsection) if dot else ''}]\n\t{key} = {value}\n"
    with open(config, "ab") as f:
        f.write(os.fsencode(text))


def _links(top: str) -> set[str]:
    """The blobs of HEAD's committed links (mode 120000) that the user's repository holds (a partial clone may lack
    one: that link then reads as changed): each is the link's target, never a file's contents. Held as rev-list
    --missing=print sees them, which never fetches a missing object (cat-file stops at one on Git 2.43)."""
    out = _git("-C", top, "ls-tree", "-r", "-z", "HEAD").stdout
    links = {entry.split()[2] for entry in out.split("\0") if entry.startswith("120000 ")}
    if not links:
        return set()
    seen = _git("-C", top, "rev-list", "--objects", "--missing=print", "HEAD^{tree}").stdout
    return links & {line.split()[0] for line in seen.splitlines() if not line.startswith("?")}


# in the history, written as the migration starts (the user's repository moves on): the project's sub-folder
# (PREFIX, "" at its top), the user's index (`ls-files --stage`), the files changed since it (`diff`), its intent-to-add
# entries, and the ignore and attribute files of the folders above the project (they apply to its files)
PREFIX = "info/harmonify-prefix"
INDEX, CHANGED, INTENT, ABOVE = "info/harmonify-index", "info/harmonify-changed", "info/harmonify-intent", "info/above"
STAGED = "info/harmonify-staged"  # the paths the user's index changes from HEAD (a staged edit)
FILTERED = "info/harmonify-filtered"  # path and raw checkout hash, NUL-separated; never the file's contents
# the project's initialized submodules, each with a history of its own (clone_history's, without file contents) in
# MODULES/<its path in the repository>, listed in SUBMODULES (NUL-separated paths), so git and JGit both read a clean
# submodule as clean and one the user changed as changed
MODULES, SUBMODULES = "harmonify-modules", "info/harmonify-submodules"
USER_EXCLUDE = "info/harmonify-user-exclude"  # the user's own ignore rules beyond .gitignore (_ignored)
USER_ATTRIBUTES = "info/harmonify-user-attributes"
RULE_FILES = (USER_EXCLUDE, "info/exclude", USER_ATTRIBUTES, "info/attributes")


# the user's settings that decide what git status reads as changed in a checkout (line ends, the executable bit,
# case, Unicode forms, links, stat data), copied into the history as git has them for the project: each a known value
# of its own, never any other setting of the user's
CHECKOUT = {"core.autocrlf": ("true", "false", "input"), "core.eol": ("lf", "crlf", "native"),
            "core.filemode": ("true", "false"), "core.ignorecase": ("true", "false"),
            "core.precomposeunicode": ("true", "false"), "core.symlinks": ("true", "false"),
            "core.checkstat": ("default", "minimal"), "core.trustctime": ("true", "false")}
BOOLEAN = {"true", "false"}  # a setting of these values is read as git's bool (on, yes, 1: true)


def _checkout_settings(top: str) -> dict[str, str]:
    """CHECKOUT's settings as git reads them for the repository at `top` (its own, the user's and the system's), each
    only with one of its known values."""
    out = {}
    listed = _git("-C", top, "config", "--null", "--list").stdout  # a key's last value wins, as `config --get` reads
    found = {key: value for key, _, value in (row.partition("\n") for row in listed.split("\0") if row)}
    for key, values in CHECKOUT.items():
        if key not in found:
            continue
        value = found[key].strip().lower()
        if value not in values and BOOLEAN <= set(values):  # on, off, yes, no, 1, 0: git's own reading
            try:
                value = _git("-C", top, "config", "--type=bool", "--get", key).stdout.strip()
            except subprocess.CalledProcessError:  # no value git reads as one
                continue
        if value in values:
            out[key] = value
    # Git's automatic length depends on object count, which drops when ordinary blobs are omitted.
    short = _git("-C", top, "rev-parse", "--short", "HEAD").stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{4,64}", short):
        raise ValueError("invalid source abbreviation")
    out["core.abbrev"] = str(len(short))
    return out


def _user_git() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "git"


def _ignored(top: str) -> bytes:
    """The ignore rules git reads for the repository at `top` besides its committed .gitignore files: its own
    info/exclude and the user's excludes file (core.excludesFile, else ~/.config/git/ignore), as data, so what the
    user's checkout ignores (a .DS_Store) the build copy ignores too. The user's first: in one file the
    later rule wins, and git reads the repository's info/exclude over the user's file."""
    return b"".join(data.rstrip(b"\n") + b"\n" for name in (USER_EXCLUDE, "info/exclude")
                    if (data := _rule(top, name)))


def _rule(top: str, name: str) -> bytes:
    return Path(_RULES[top][name]).read_bytes()


def git_program() -> Path | None:
    """The git harmonify runs, and its Gradle builds too: on Windows the one setup installs (Portable Git, never on
    PATH) or the user's, as system.git.program finds it; elsewhere PATH's."""
    return system_git.program() if sys.platform == "win32" else host.which("git")


def _repository(root: Path) -> tuple[Path, Path] | None:
    # A worktree marker, never Git's implicit discovery of repository-shaped tracked content.
    for work in (root, *root.parents):
        marker = work / ".git"
        if marker.is_dir() and not files.is_link(marker):
            return work, marker
        data = files.read_beneath(work, ".git", 32768, single=True)
        if data is not None and data.startswith(b"gitdir: "):
            path = Path(os.fsdecode(data[8:].strip()))
            return work, (work / path).resolve()
    return None


def _global_files(git: Path, cwd: Path) -> tuple[Path, ...]:
    """Only user-owned global configuration, never repository configuration, chooses extra readable files."""
    found = [Path.home() / ".gitconfig", *(_user_git() / n for n in ("config", "ignore", "attributes"))]
    result = subprocess.run([str(git), "config", "--global", "--includes", "--null", "--show-origin", "--list"],
                            cwd=cwd, env=env.allowed() | GIT_ENV, capture_output=True, timeout=30)
    for item in os.fsdecode(result.stdout).split("\0"):
        if item.startswith("file:"):
            found.append(Path(item[5:]).expanduser().absolute())
        elif item.startswith(("core.excludesfile\n", "core.attributesfile\n")):
            found.append(Path(item.split("\n", 1)[1]).expanduser().absolute())
    return tuple(p for p in dict.fromkeys(found) if p.exists())


def clone_history(root: Path, dest: Path) -> str | None:
    """Inspect and clone source metadata inside one read-only-source box, then import only bounded regular data.
    Repository callbacks have no access to the customer's other files or to the retained history.
    """
    from harmonify.system import box

    git = git_program()
    if git is None:
        return "no Git found: the build copy has no Git history, a build script that runs git fails"
    root = root.resolve()
    try:
        found = _repository(root)
        if found is None:
            return None
        work, gitdir = found
        metadata = [gitdir]
        if common := files.read_beneath(gitdir, "commondir", 32768, single=True):
            metadata.append((gitdir / os.fsdecode(common).strip()).resolve())
        with tempfile.TemporaryDirectory(prefix="harmonify-git-") as name, files.pinning(Path(name)):
            scratch = Path(name)
            export, probe = scratch / "export", scratch / "probe"
            export.mkdir()
            probe.mkdir()
            output = export / "history"
            globals_ = _global_files(git, scratch)
            allowed = {k: v for k, v in env.allowed().items() if k not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")}
            allowed |= GIT_ENV
            allowed["PATH"] = os.pathsep.join((str(git.parent), allowed.get("PATH", "")))
            reads = (work, *metadata, *globals_, git.parent.parent)
            hidden = (*box.secrets(keep=work), _user_git() / "credentials")
            policy = box.Policy(ro=reads, rw=(export,), hidden=hidden, cwd=work,
                                env=box.own_temp(export / "tmp", allowed))
            private = (*hidden, *(Path(p) for p in box.private_paths(policy)))
            configured = _source_call(policy, git, root, output, "files")
            if not isinstance(configured, dict):
                raise ValueError("invalid source rule files")
            snapshots = {export: {}, probe: {}}
            for n, (top, sources) in enumerate(configured.items()):
                if not isinstance(top, str) or not isinstance(sources, dict) or set(sources) != set(RULE_FILES) \
                        or not all(isinstance(v, str) for v in sources.values()):
                    raise ValueError("invalid source rule files")
                for trees in snapshots.values():
                    trees[top] = {}
                for i, (kind, filename) in enumerate(sources.items()):
                    path = Path(filename).resolve()
                    rules = _rule_snapshot(path, export / f"check-rule-{n}-{i}", private)
                    copied = f"rule-{n}-{i}"
                    for folder, trees in snapshots.items():
                        files.replace_beneath(scratch, folder.relative_to(scratch) / copied, rules)
                        trees[top][kind] = str(folder / copied)
            for folder, trees in snapshots.items():
                files.replace_beneath(scratch, folder.relative_to(scratch) / "source-rules.json",
                                      json.dumps(trees).encode())
            warned = _source_call(policy, git, root, output, "snapshot", str(export / "source-rules.json"))
            if warned is not None:
                if not isinstance(warned, str):
                    raise ValueError("invalid source Git result")
                return warned
            if output.exists():
                _import_history(output, dest, [4 << 30])
                probing = box.Policy(ro=reads, rw=(probe,), hidden=hidden, cwd=work,
                                     env=box.own_temp(probe / "tmp", allowed))
                changes = _source_call(probing, git, root, probe / "unused", "changes", str(probe / "source-rules.json"))
                _import_changes(dest, work, changes)
    except (OSError, subprocess.SubprocessError, ValueError, files.Replaced) as e:
        files.remove_tree(dest)
        return f"no Git history for the build copy, a build script that runs git fails: {_why(e)}"
    return None


def _rule_snapshot(path: Path, scratch: Path, private: tuple[Path, ...]) -> bytes:
    from harmonify.android import withhold

    if not path.name or any(path.is_relative_to(p.resolve()) for p in private):
        return b""
    data = files.read_beneath(path.parent, path.name, 1 << 20) or b""
    scratch.mkdir()
    files.replace_beneath(scratch, path.name, data)
    withheld = withhold.scan(scratch, allow_service=False)
    return b"" if withheld.files or withheld.replaced else data


def _source_call(policy: box.Policy, git: Path, root: Path, output: Path, *args: str) -> object:
    from harmonify.system import box

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as errors:
        child = box.popen(policy, [sys.executable, "-I", "-m", __name__, str(git), str(root), str(output), *args],
                          stdin=subprocess.DEVNULL, stdout=out, stderr=errors)
        try:
            child.communicate(timeout=GIT_MINUTES * 60)
        except BaseException:
            child.kill()
            child.communicate()
            raise
        if child.returncode:
            raise ValueError(f"source Git inspection exited {child.returncode}")
        if out.tell() > 256 << 20:
            raise ValueError("source Git result too large")
        out.seek(0)
        return json.load(out)


def _source(root: Path) -> tuple[Path, Path] | None:
    found = _repository(root)
    if found is not None:
        work, gitdir = found
        if str(work) not in _SOURCE:
            fd, name = tempfile.mkstemp(prefix="source-index-")
            os.close(fd)
            index = Path(name)
            source_index = gitdir / "index"
            if source_index.is_file():
                shutil.copyfile(source_index, index)
            else:
                index.unlink()
            _SOURCE[str(work)] = gitdir, index
            _CONFIG[str(work)] = gitdir
            view = _metadata(work, gitdir)
            if _PROBE:
                _probe_config(work, view)
            _SOURCE[str(work)] = view, index
        return work, _SOURCE[str(work)][0]
    return None


def _metadata(work: Path, gitdir: Path) -> Path:
    """A callback-free repository view: source objects and refs, with none of its executable configuration."""
    common = gitdir
    if value := files.read_beneath(gitdir, "commondir", 32768, single=True):
        common = (gitdir / os.fsdecode(value).strip()).resolve()
    fmt, shallow = _git("-C", str(work), "rev-parse", "--show-object-format", "--is-shallow-repository").stdout.split()
    _FACTS[str(work)] = fmt, shallow == "true"
    view = Path(tempfile.mkdtemp(prefix="source-metadata-"))
    _git("init", "-q", "--bare", f"--object-format={fmt}", str(view))
    _configure(view / "config", [("uploadpack.allowFilter", "true")])
    for base in dict.fromkeys((common, gitdir)):
        if (base / "refs").is_dir():
            shutil.copytree(base / "refs", view / "refs", dirs_exist_ok=True)
    for base, name in ((gitdir, "HEAD"), (common, "packed-refs"), (common, "shallow")):
        if (base / name).is_file():
            shutil.copyfile(base / name, view / name)
    (view / "objects/info/alternates").write_bytes(f"{(common / 'objects').as_posix()}\n".encode())
    return view


def _probe_config(work: Path, view: Path) -> None:
    """Executable filters get a disposable Git directory for their caches, separate from the retained export."""
    top = str(work)
    settings = _git("-C", top, "config", "--includes", "--null", "--list", stdin=b"").stdout
    rows = [(key, value) for key, _, value in (os.fsdecode(row).partition("\n") for row in settings.split(b"\0") if row)]
    for name in ("info/exclude", "info/attributes"):
        (view / name).write_bytes(_rule(top, name))
    _configure(view / "config", [*(row for row in rows if not row[0].startswith(("include.", "includeif."))),
                                 ("core.excludesFile", _RULES[top][USER_EXCLUDE]),
                                 ("core.attributesFile", _RULES[top][USER_ATTRIBUTES])])


def _source_changes(root: Path) -> dict[str, dict[str, str]]:
    found = _source(root)
    if found is None:
        return {}
    work, _ = found
    top = str(work)
    # one diff, so the repository's own filters run once: each change's status, then its path (--no-renames: one path)
    rows = _git("-C", top, "diff", "--no-ext-diff", "--no-textconv", "--name-status", "--no-renames", "-z",
                stdin=b"").stdout.split(b"\0")[:-1]
    pairs = list(zip(rows[::2], rows[1::2], strict=True))
    out = {top: {CHANGED: b"".join(p + b"\0" for _, p in pairs).hex(),
                 INTENT: b"".join(p + b"\0" for s, p in pairs if s == b"A").hex()}}  # added: an intent-to-add entry
    prefix = root.relative_to(work).as_posix()
    for path in _gitlinks(top, "" if prefix == "." else prefix):
        out |= _source_changes(work / os.fsdecode(path))
    return out


def _import_changes(history: Path, work: Path, result: object) -> None:
    """Callbacks return only state facts about paths already present in the trusted source index."""
    if not isinstance(result, dict):
        raise ValueError("invalid source changes")
    for saved, tree in _modules(history, work):
        entries = files.read_beneath(saved, INDEX, 256 << 20, single=True) or b""
        known = {e.split(b"\t", 1)[1] for e in entries.split(b"\0") if e}
        values = result.get(str(tree))
        if not isinstance(values, dict):
            raise ValueError("missing source changes")
        for name in (CHANGED, INTENT):
            if not isinstance(values.get(name), str):
                raise ValueError("invalid source changes")
            paths = [p for p in bytes.fromhex(values[name]).split(b"\0") if p]
            if not set(paths) <= known:
                raise ValueError("source change names an unknown path")
            files.replace_beneath(saved, name, b"".join(p + b"\0" for p in sorted(set(paths))))


def _source_files(root: Path) -> dict[str, dict[str, str]]:
    """Find effective rule files inside containment; all enter the export through the same vetted snapshot."""
    found = _source(root)
    if found is None:
        return {}
    work, _ = found
    sources = {}
    for name, key, default in ((USER_EXCLUDE, "core.excludesFile", "ignore"),
                               (USER_ATTRIBUTES, "core.attributesFile", "attributes")):
        try:
            value = _git("-C", str(work), "config", "--path", "--get", key).stdout.strip()
            path = work / value
        except subprocess.CalledProcessError:
            path = _user_git() / default
        sources[name] = str(path.absolute())
    for name in ("info/exclude", "info/attributes"):
        value = _git("-C", str(work), "rev-parse", "--git-path", name).stdout.strip()
        sources[name] = str((work / value).absolute())
    out = {str(work): sources}
    prefix = root.relative_to(work).as_posix()
    for path in _gitlinks(str(work), "" if prefix == "." else prefix):
        out |= _source_files(work / os.fsdecode(path))
    return out


def _import_history(source: Path, dest: Path, budget: list[int]) -> None:
    """No config, hooks, alternates or linked files cross back from the source box."""
    with files.pinning(source):
        _import_repository(source, dest, budget)


def _import_repository(source: Path, dest: Path, budget: list[int]) -> None:
    from harmonify.android.project import walk_beneath

    dest.mkdir(parents=True)
    names = {"HEAD", "packed-refs", "shallow", PREFIX, INDEX, CHANGED, INTENT, STAGED, SUBMODULES,
             FILTERED, USER_EXCLUDE, "info/exclude", USER_ATTRIBUTES, "info/attributes"}
    prefix = Path(os.fsdecode(files.read_beneath(source, PREFIX, 32768, single=True) or b""))
    if prefix.is_absolute() or ".." in prefix.parts:
        raise ValueError("invalid source prefix")
    ancestors = {(Path(ABOVE, *prefix.parts[:n]) / name).as_posix()
                 for n in range(len(prefix.parts)) for name in (".gitignore", ".gitattributes")}
    for entry in walk_beneath(source, lambda p: p != MODULES, lambda *_: False, 0):
        if entry.kind == "dir":
            continue
        rel = entry.rel
        allowed = rel in names or rel.startswith("refs/") or bool(re.fullmatch(
            r"objects/(?:[0-9a-f]{2}/[0-9a-f]{38,62}|pack/pack-[0-9a-f]{40,64}\.(?:pack|idx|rev))", rel)) \
            or rel in ancestors
        if not allowed:
            continue
        _import_file(source, rel, dest, budget)
    settings = files.read_beneath(source, "info/harmonify-settings", 16384, single=True)
    values = json.loads(settings or b"null")
    valid = CHECKOUT | {"extensions.objectformat": ("sha256",), "core.repositoryformatversion": ("1",),
                        "core.abbrev": tuple(str(n) for n in range(4, 65))}
    if not isinstance(values, dict) or any(k not in valid or v not in valid[k] for k, v in values.items()):
        raise ValueError("invalid checkout settings")
    (dest / "objects").mkdir(exist_ok=True)
    (dest / "refs").mkdir(exist_ok=True)
    _configure(dest / "config", ({"core.repositoryformatversion": "0", "core.bare": "false", "gc.auto": "0"}
                                 | values).items())
    objects = _git("--git-dir", str(dest), "cat-file", "--batch-all-objects",
                   "--batch-check=%(objecttype) %(objectname)").stdout.splitlines()
    tree = _git("--git-dir", str(dest), "ls-tree", "-r", "-z", "HEAD").stdout
    links = {entry.split()[2] for entry in tree.split("\0") if entry.startswith("120000 ")}
    if {line.split()[1] for line in objects if line.startswith("blob ")} - links:
        raise ValueError("the snapshot holds file contents")
    listed = files.read_beneath(dest, SUBMODULES, 1 << 20, single=True) or b""
    for path in filter(None, listed.split(b"\0")):
        rel = Path(MODULES, os.fsdecode(path))
        files.make_beneath(dest, rel.parent)
        # The source pin anchors the submodule walk too, including every component of its name.
        _import_history(source / rel, dest / rel, budget)


def _import_file(source: Path, rel: str, dest: Path, budget: list[int]) -> None:
    fd = files.open_beneath(source, rel, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as src:
        before = os.fstat(src.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > min(1 << 30, budget[0]):
            raise ValueError("invalid history file")
        if Path(rel).parent.parts:
            files.make_beneath(dest, Path(rel).parent)
        out = files.open_beneath(dest, rel, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
        left = before.st_size
        with os.fdopen(out, "wb") as dst:
            while left:
                data = src.read(min(left, 1 << 20))
                if not data:
                    raise ValueError("history file changed")
                dst.write(data)
                left -= len(data)
        after = os.fstat(src.fileno())
        snapshot = lambda st: (st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if src.read(1) or snapshot(before) != snapshot(after):
            raise ValueError("history file changed")
        budget[0] -= before.st_size


def _clone_history(root: Path, dest: Path) -> str | None:
    """Inside the source box, retain metadata and checkout facts for this project and its initialized submodules.
    Only committed link-target blobs may accompany the commits and trees; all ordinary file contents are excluded.
    """
    if (_PROGRAM or git_program()) is None:
        return "no Git found: the build copy has no Git history, a build script that runs git fails"
    try:
        found = _source(root)
        if found is None:
            return None
        work, gitdir = found
        top = str(work)
    except (OSError, subprocess.SubprocessError):  # nothing a build script could read: no warning
        SCAFFOLD.info("build copy: the project is in no Git repository, so it has no Git history")
        return None
    try:
        # a shallow repository (a CI checkout) to its own depth, with its branches: past it git would fetch the
        # missing history, file contents and all
        fmt, shallow = _FACTS[top]
        depth = [f"--depth={_git('-C', top, 'rev-list', '--count', 'HEAD').stdout.strip()}"] if shallow else []
        _git("clone", "-q", "--mirror", "--filter=blob:none", *depth, *(["--no-single-branch"] if depth else []),
             gitdir.as_uri(), str(dest))  # file transport: a local clone ignores the filter
        try:  # HEAD as the user has it: a detached one stays detached (clone would name a branch at its commit)
            _git("-C", top, "symbolic-ref", "-q", "HEAD")
        except subprocess.CalledProcessError:
            _git("-C", str(dest), "update-ref", "--no-deref", "HEAD", _git("-C", top, "rev-parse", "HEAD").stdout.strip())
        if links := _links(top):  # copied as a pack: a target's bytes as they are, whatever its encoding
            pack = _git("-C", top, "pack-objects", "-q", "--stdout", stdin="\n".join(sorted(links)).encode()).stdout
            _git("-C", str(dest), "unpack-objects", "-q", stdin=pack)
        listed = _git("-C", str(dest), "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)")
        if {line.split()[1] for line in listed.stdout.splitlines() if line.startswith("blob ")} - links:
            # the filter refused (file contents came, the withheld files' too): only the links' targets may be here
            raise ValueError("the clone holds file contents")
        prefix = root.relative_to(work).as_posix()
        prefix = "" if prefix == "." else prefix
        (dest / "info").mkdir(exist_ok=True)
        (dest / PREFIX).write_text(prefix, encoding="utf-8")
        # bytes: a name as git has it, whatever its encoding. The index's blob names only, never their contents
        for name, args in ((INDEX, ["ls-files", "--stage"]),
                           (STAGED, ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames"])):
            (dest / name).write_bytes(_git("-C", top, *args, "-z", stdin=b"").stdout)
        _filtered_snapshot(work, dest, fmt)
        for folder in [Path(*Path(prefix).parts[:n]) for n in range(len(Path(prefix).parts))]:
            for rules in (".gitignore", ".gitattributes"):
                if (src := Path(top) / folder / rules).is_file() and not src.is_symlink():
                    (dest / ABOVE / folder).mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest / ABOVE / folder / rules)
        (dest / USER_EXCLUDE).write_bytes(_ignored(top))
        (dest / "info/exclude").write_bytes(_ignored(top))  # a submodule's; the project's gets harmonify's own too
        for name in (USER_ATTRIBUTES, "info/attributes"):
            (dest / name).write_bytes(_rule(top, name))
        checkout = _checkout_settings(top)
        if fmt == "sha256":
            checkout |= {"extensions.objectformat": "sha256", "core.repositoryformatversion": "1"}
        (dest / "info/harmonify-settings").write_text(json.dumps(checkout), encoding="utf-8")
        cloned = []
        # each initialized submodule in the project, from its own repository
        for path in _gitlinks(top, prefix, (dest / INDEX).read_bytes()):
            if (warned := _clone_history(Path(top, os.fsdecode(path)), dest / MODULES / os.fsdecode(path))) is None:
                cloned.append(path)
            else:
                SCAFFOLD.warning(f"build copy: the submodule {os.fsdecode(path)}: {warned}")
        (dest / SUBMODULES).write_bytes(b"".join(p + b"\0" for p in cloned))
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        files.remove_tree(dest)
        return f"no Git history for the build copy, a build script that runs git fails: {type(e).__name__}"
    return None


def _filtered_snapshot(work: Path, dest: Path, fmt: str) -> None:
    entries = (dest / INDEX).read_bytes().split(b"\0")
    names = [e.split(b"\t", 1)[1] for e in entries if e.startswith(b"100")]
    attrs = _git("-C", str(work), "check-attr", "-z", "--stdin", "filter",
                 stdin=b"".join(p + b"\0" for p in names)).stdout.split(b"\0")
    snapshots = []
    for path, _, value in zip(attrs[0::3], attrs[1::3], attrs[2::3]):
        if value not in (b"unspecified", b"unset") and (raw := _raw_id(work, path, fmt)) is not None:
            snapshots.append(path + b"\0" + raw[0] + b"\0")
    (dest / FILTERED).write_bytes(b"".join(snapshots))


def _raw_id(root: Path, path: bytes, fmt: str) -> tuple[bytes, os.stat_result] | None:
    try:
        fd = files.open_beneath(root, os.fsdecode(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) |
                                getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            return None
        if before.st_size > 1 << 30:
            raise OSError("filtered file exceeds the snapshot limit")
        digest = hashlib.new(fmt, f"blob {before.st_size}\0".encode())
        left = before.st_size
        while left:
            data = stream.read(min(left, 1 << 20))
            if not data:
                return None
            digest.update(data)
            left -= len(data)
        after = os.fstat(stream.fileno())
        if stream.read(1) or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            return None
        return f"{before.st_size} {digest.hexdigest()}".encode(), after


def _filtered_entries(history: Path) -> list[tuple[bytes, bytes]]:
    data = files.read_beneath(history, FILTERED, 256 << 20, single=True) or b""
    parts = data.split(b"\0")[:-1]
    return list(zip(parts[::2], parts[1::2], strict=True))


def _refresh_filters(history: Path, root: Path, gitdir: Path) -> None:
    entries = _filtered_entries(history)
    if not entries:
        return
    same = {}
    for path, baseline in entries:
        fmt = "sha256" if len(baseline.split()[1]) == 64 else "sha1"
        raw = _raw_id(root, path, fmt)
        if raw is not None and raw[0] == baseline:
            same[path] = raw[1]
    if same:
        _git("--git-dir", str(gitdir), "--work-tree", str(root), "update-index", "--index-version=2")
        _filter_stat_cache(gitdir, same, fmt)


def _filter_stat_cache(gitdir: Path, same: dict[bytes, os.stat_result], fmt: str) -> None:
    """Prime only unchanged filtered files' stat cache, preserving object IDs and staged changes.
    Git's v2/v3 index layout: https://git-scm.com/docs/index-format. Later edits invalidate these stats normally.
    """
    data = bytearray(files.read_beneath(gitdir, "index", 256 << 20, single=True) or b"")
    width = hashlib.new(fmt).digest_size
    if len(data) < 12 + width or data[:4] != b"DIRC" or struct.unpack_from("!I", data, 4)[0] not in (2, 3):
        raise OSError("invalid Git index")
    count = struct.unpack_from("!I", data, 8)[0]
    pos, end = 12, len(data) - width
    for _ in range(count):
        start = pos
        if pos + 42 + width > end:
            raise OSError("incomplete Git index")
        flags = struct.unpack_from("!H", data, pos + 40 + width)[0]
        name = pos + 42 + width + (2 if flags & 0x4000 else 0)
        stop = data.find(b"\0", name, end)
        if stop < 0:
            raise OSError("incomplete Git index path")
        if (st := same.get(bytes(data[name:stop]))) is not None:
            mode = struct.unpack_from("!I", data, start + 24)[0]
            values = system_git.index_stat(st, mode)
            struct.pack_into("!10I", data, start, *(v & 0xffffffff for v in values))
        pos = start + ((stop + 1 - start + 7) // 8) * 8
    data[end:] = hashlib.new(fmt, data[:end]).digest()
    files.replace_beneath(gitdir, "index", bytes(data))
    # A racy-clean entry is rehashed even when its stats match. Keep this private cache newer than the files it
    # certifies, including a checkout with future mtimes; edits still invalidate the cached stats normally.
    stamp = max((gitdir / "index").stat().st_mtime_ns, max(st.st_mtime_ns for st in same.values()) + 10**9)
    os.utime(gitdir / "index", ns=(stamp, stamp))


def _gitlinks(top: str, prefix: str, staged: bytes | None = None) -> list[bytes]:
    """The submodules in the index of the repository at `top` (mode 160000) that are in the project (`prefix`) and
    checked out (a .git there): their paths in the repository, as git has them. `staged`: its `ls-files --stage -z`
    when the caller has it already."""
    out = _git("-C", top, "ls-files", "--stage", "-z", stdin=b"").stdout if staged is None else staged
    paths = [e.split(b"\t", 1)[1] for e in out.split(b"\0") if e.startswith(b"160000 ")]
    within = os.fsencode(prefix + "/") if prefix else b""
    return [p for p in paths if (p + b"/").startswith(within)
            and os.path.lexists(os.path.join(os.fsencode(top), p, b".git"))]


def _modules(history: Path, work: Path) -> Iterator[tuple[Path, Path]]:
    """Each repository the build copy holds, with its history: the project's (`history`, its work tree `work`), then
    its submodules', theirs in turn."""
    yield history, work
    listed = history / SUBMODULES
    for path in (p for p in listed.read_bytes().split(b"\0") if p) if listed.is_file() else ():
        yield from _modules(history / MODULES / os.fsdecode(path), work / os.fsdecode(path))


def history_reads(m: Migration) -> tuple[Path, ...]:
    """What a build box reads, besides the build copy it writes, for git and JGit to find the history: the history,
    and above a sub-folder project the folders around it (build_root: the build's .git, the ABOVE files; git reads its
    folder from there)."""
    return (m.history, *((m.build_root,) if m.build_copy != m.build_root else ()))  # the .git link: above the copy


def _why(e: Exception) -> str:
    """A failed git call's own words, else the error."""
    err = e.stderr if isinstance(e, subprocess.CalledProcessError) else None
    err = err.decode("utf-8", "replace") if isinstance(err, bytes) else err
    return err.strip() if err and err.strip() else str(e)


AGENT_GIT = "agent-git"  # in harmonify-data: the agent's own .git in the build copy, set aside during a build
PRIVATE = "git-build"  # in harmonify-data: a build's own .git folders, hidden from every round (box.HARMONIFYS)
LINKED = "harmonify-linked"  # in the history and in a build's .git folder: its token, so no other .git is deleted
INDEX_FILE = "index"  # the history's copy of the build copy's index (link_history), put in each build's .git
NO_EXCLUDES = "info/no-excludes"  # in a build's .git: its core.excludesFile, empty
# a build box's git reads the repository's own config only: the user's (~/.gitconfig, ~/.config/git) is out of the
# box, where macOS's refuses a file that exists and git then stops (128); the settings that decide a status are in the
# history's config already (_checkout_settings), the user's ignore rules in its info/exclude (_ignored)
# ("/dev/null" as written: Git for Windows opens it as its null device)
BOX_GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def history_writes(m: Migration) -> tuple[Path, ...]:
    """What a build box writes, besides the build copy, for git: harmonify-data/git-build, where each build gets its
    .git folders (history_linked). Made here when the project has a history, so the box can name it before the
    build; nothing when it has none."""
    if not (m.history / "HEAD").is_file():
        return ()
    return (_private_root(m),)


def _gitdirs(m: Migration) -> Iterator[tuple[Path, Path, Path]]:
    """(history, the build copy's folder of that repository, its build-time .git folder): the project's
    repository's, then each submodule's."""
    for history, work in _modules(m.history, m.git_tree):
        rel = work.relative_to(m.git_tree)
        yield history, work, m.data / PRIVATE / ("modules" / rel if rel.parts else Path())


@contextlib.contextmanager
def history_linked(m: Migration, view: Callable[[Path], Path] | None = None) -> Iterator[None]:
    """The build copy's .git, only while harmonify builds it: a `gitdir:` file naming a throwaway .git folder in
    harmonify-data/git-build, which every round's sandbox hides, so a build finds a repository and the agent's
    commands read nothing through it. Whatever the agent left at .git is set aside and put back after. Any step
    failing undoes what was made: the build then runs without the history."""
    own = m.build_copy / ".git"
    if not (m.history / "HEAD").is_file() or not m.build_copy.is_dir():
        yield
        return
    restore_agent_git(m)  # a killed build's leftovers first
    try:
        token = secrets.token_hex(16).encode()
        files.atomic_write(m.history / LINKED, token, mode=0o600, prefix=".linked-tmp-")  # first: undone by restore
        if os.path.lexists(own):  # the agent's (it writes only the build copy, never the folders above it)
            files.remove_tree(m.data, AGENT_GIT)  # an older one set aside, never put back: the agent's newer one wins
            files.rename_beneath(m.build_root, own.relative_to(m.build_root), m.data, AGENT_GIT)
        _clear_private(m)
        for history, work, gitdir in _gitdirs(m):
            # the project's .git in build_root, above the build copy: never in the folder a round's commands write,
            # where Codex refuses a link at .git; a submodule's in its own folder, as git looks for it
            made = m.build_root / ".git" if work == m.git_tree else work / ".git"
            if os.path.lexists(made) or not work.is_dir() or not (history / "HEAD").is_file():  # a submodule's folder
                continue  # holding a .git (the user's own): never replaced
            _private_gitdir(history, gitdir, token, view, work)  # its work tree named: JGit 5 would take the folder above
            # the gitdir a .git file names
            files.replace_beneath(m.build_root, made.relative_to(m.build_root),
                                  _pointer(view(gitdir) if view is not None else gitdir), 0o644, ".git-tmp-")
            if (gitdir / "index").is_file():
                _refresh_filters(history, work, gitdir)
    except (OSError, subprocess.SubprocessError) as e:
        SCAFFOLD.warning(f"build copy: this build has no Git history, a build script that runs git fails: {_why(e)}")
        restore_agent_git(m)
        yield
        return
    try:
        yield
    finally:
        restore_agent_git(m)


def _private_gitdir(history: Path, gitdir: Path, token: bytes, view: Callable[[Path], Path] | None,
                    tree: Path | None = None) -> None:
    """A build's own .git folder for the repository whose history is `history`: its HEAD, config, refs and shallow
    list copied, its objects the history's (objects/info/alternates), its index the build copy's: the layout every
    git and JGit reads, written here and thrown away after the build. `tree`: its work tree (core.worktree, as the
    box sees it), which git and JGit (5.x too) both read."""
    (gitdir / "objects/info").mkdir(parents=True)
    for name in ("HEAD", "config", "packed-refs", "shallow"):
        if (history / name).is_file():
            shutil.copyfile(history / name, gitdir / name)
    shutil.copytree(history / "refs", gitdir / "refs", symlinks=True)
    objects = (view(history) if view is not None else history) / "objects"
    (gitdir / "objects/info/alternates").write_bytes(f"{objects.as_posix()}\n".encode())  # LF: git reads a CR as the
    # path's
    seen = view or (lambda p: p)
    (gitdir / "info").mkdir()
    # the user's excludes file is in info/exclude already: an empty one, so none is read from the home, which the box
    # keeps out (BOX_GIT_ENV); a file, which git and JGit read alike on every system
    (gitdir / NO_EXCLUDES).write_bytes(b"")
    (gitdir / USER_ATTRIBUTES).write_bytes((history / USER_ATTRIBUTES).read_bytes()
                                         if (history / USER_ATTRIBUTES).is_file() else b"")
    _configure(gitdir / "config", [*([("core.worktree", str(seen(tree)))] if tree is not None else []),
                                   ("core.excludesFile", str(seen(gitdir / NO_EXCLUDES))),
                                   ("core.attributesFile", str(seen(gitdir / USER_ATTRIBUTES)))])
    for name in ("info/exclude", "info/attributes"):
        if (history / name).is_file():
            shutil.copyfile(history / name, gitdir / name)
    if (history / INDEX_FILE).is_file():
        shutil.copyfile(history / INDEX_FILE, gitdir / "index")
    (gitdir / LINKED).write_bytes(token)


def _pointer(target: Path) -> bytes:
    """A .git file naming the .git folder `target` (`gitdir:`), which git and every JGit read: no link, so no
    junction Windows refuses to go through and none Codex's .git protection refuses."""
    return f"gitdir: {target}\n".encode()


def _private_root(m: Migration) -> Path:
    root = m.data / PRIVATE
    if files.pinned(root):
        files.check(root)
    else:
        files.make_beneath(m.data, PRIVATE)
        files.pin(root)
    return root


def _clear_private(m: Migration) -> None:
    # Commands already running keep their deny mounts on this directory's identity.
    root = _private_root(m)
    with os.scandir(root) as children:
        names = [p.name for p in children]
    for name in names:
        files.remove_tree(m.data, f"{PRIVATE}/{name}")


def restore_agent_git(m: Migration) -> None:
    """Remove only a build's Git pointers, import its regular index, and restore the agent's checkpoint repository.
    Pointer and index transfers are anchored below trusted migration roots and refuse linked parents.
    """
    aside = m.data / AGENT_GIT
    token = files.read_beneath(m.history, LINKED, 32, single=True)
    if token is not None:
        for history, work, gitdir in reversed(list(_gitdirs(m))):
            made = m.build_root / ".git" if work == m.git_tree else work / ".git"
            rel = made.relative_to(m.build_root)
            pointer = files.read_beneath(m.build_root, rel, 32768, single=True)
            private = gitdir.relative_to(m.data)
            if pointer is not None and pointer.startswith(b"gitdir: ") \
                    and files.read_beneath(m.data, private / LINKED, 32, single=True) == token:
                index = files.read_beneath(m.data, private / "index", 256 << 20, single=True)
                if index is not None:
                    files.replace_beneath(history, INDEX_FILE, index)
                files.unlink_beneath(m.build_root, rel)
        _clear_private(m)
        files.unlink_beneath(m.history, LINKED)
    own = m.build_copy / ".git"
    if own.is_dir() and not files.is_link(own) and not (own / "HEAD").exists():
        files.remove_tree(m.build_root, str(own.relative_to(m.build_root)))
    if os.path.lexists(aside) and not os.path.lexists(own):
        files.rename_beneath(m.data, AGENT_GIT, m.build_root, own.relative_to(m.build_root))


def link_history(m: Migration) -> None:
    """The history's index as the user's was at the migration's start, so git and JGit compare the build copy as the
    user's repository does. What the copy leaves out on purpose is marked skip-worktree unless the user had changed
    it, and harmonify's own files are ignored."""
    from harmonify.migration.build_fix import OWN  # imports this module

    if not m.history.is_dir():
        return
    rel = m.build_copy.relative_to(m.git_tree).as_posix()
    pre = "" if rel == "." else rel + "/"
    (m.history / "info").mkdir(exist_ok=True)
    user = (m.history / USER_EXCLUDE).read_bytes() if (m.history / USER_EXCLUDE).is_file() else b""
    (m.history / "info/exclude").write_bytes(user + "".join(f"/{pre}{n}\n" for n in sorted(OWN)).encode())
    try:
        if (m.history / ABOVE).is_dir():
            shutil.copytree(m.history / ABOVE, m.build_root, dirs_exist_ok=True)
        with history_linked(m):
            _index(m, tuple(f"{pre}{n}".encode() for n in OWN))
    except (OSError, subprocess.SubprocessError) as e:
        SCAFFOLD.warning(f"build copy: no Git index, git status reads every file as new: {_why(e)}")


def _index(m: Migration, own: tuple[bytes, ...] = ()) -> None:
    """link_history's index, of the project's repository and each submodule's (_modules). `own`: the paths in the
    project's repository of the files harmonify itself writes in the build copy (build_fix.OWN: local.properties and
    gradle-daemon-jvm.properties rewritten before every build)."""
    for history, work, gitdir in _gitdirs(m):
        if gitdir.is_dir():
            _index_of(history, work, gitdir, own if work == m.git_tree else ())


def _index_of(history: Path, root: Path, gitdir: Path, own: tuple[bytes, ...] = ()) -> None:
    """One repository's index: the user's entries (an intent-to-add one as intent-to-add), what the copy never holds
    skipped (never the user's own changes), the stat data refreshed."""
    top = os.fsencode(root)

    def noted(name: str) -> list[bytes]:
        p = history / name
        return [x for x in p.read_bytes().split(b"\0") if x] if p.is_file() else []

    intent, changed, staged = set(noted(INTENT)), set(noted(CHANGED)), set(noted(STAGED))
    filtered = [(p, raw) for p, raw in _filtered_entries(history) if p not in intent | changed | staged
                and os.path.isfile(os.path.join(top, p))]
    files.replace_beneath(history, FILTERED, b"".join(p + b"\0" + raw + b"\0" for p, raw in filtered))
    entries = [(e, e.split(b"\t", 1)[1]) for e in noted(INDEX)]
    (gitdir / "index").unlink(missing_ok=True)  # the last copy's
    _git("-C", str(root), "update-index", "-z", "--index-info",
         stdin=b"".join(e + b"\0" for e, path in entries if path not in intent))
    if names := [p for p in intent if os.path.lexists(os.path.join(top, p))]:
        # intent to add: a change in the index, with no file's contents written into the history
        _git("--literal-pathspecs", "-C", str(root), "add", "-N", "-f", "--pathspec-from-file=-",
             "--pathspec-file-nul", stdin=b"".join(p + b"\0" for p in names))
    def owned(p: bytes) -> bool:
        return any(p == o or p.startswith(o + b"/") for o in own)

    # what the copy never holds, and a committed file harmonify rewrites (`own`) the user hadn't changed, staged or
    # not: neither is the user's change
    if left_out := [p for _, p in entries if p not in changed and p not in intent
                    and (not os.path.lexists(os.path.join(top, p)) or (owned(p) and p not in staged))]:
        _git("-C", str(root), "update-index", "--skip-worktree", "-z", "--stdin",
             stdin=b"".join(p + b"\0" for p in left_out))
    # one the user had changed in the work tree: its index entry names the user's bytes as the copy has them now,
    # before harmonify rewrites it (the blob's ID only, never written: --info-only), so the build reads it changed
    # even when the rewrite puts the committed bytes back
    if edited := [p for _, p in entries if p in changed and p not in intent and owned(p)
                  and os.path.isfile(os.path.join(top, p))]:
        _git("-C", str(root), "update-index", "--info-only", "-z", "--stdin",
             stdin=b"".join(p + b"\0" for p in edited))
    try:
        _git("-C", str(root), "update-index", "-q", "--refresh")
    except subprocess.CalledProcessError:  # it exits 1 for a changed file: the index is made all the same
        pass
    _refresh_filters(history, root, gitdir)


if __name__ == "__main__":
    _PROGRAM = Path(sys.argv[1])
    _SOURCE = {}
    _PROBE = sys.argv[4] == "changes"
    if sys.argv[4] == "files":
        result = _source_files(Path(sys.argv[2]))
    else:
        _RULES = json.loads(Path(sys.argv[5]).read_bytes())
        result = _source_changes(Path(sys.argv[2])) if _PROBE else _clone_history(Path(sys.argv[2]), Path(sys.argv[3]))
    print(json.dumps(result))
