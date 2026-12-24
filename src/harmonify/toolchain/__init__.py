"""The tool folder (`tools_dir`): what harmonify downloads, one folder per tool and version
(`<tools_dir>/<kind>/<version>/`), each used only once its `.complete` marker is there. Light at import: hmfy reaches
`toolchain.java` through config."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harmonify import config
from harmonify.messages import Key, t
from harmonify import system
from harmonify.system import files, host
from harmonify.toolchain import paths, unpack

COMPLETE = ".complete"
DOWNLOADS = ".downloads"
# the names harmonify writes in a tool folder, each made through these constants; a move of the tool folder carries
# only these (cache.move), whatever else the folder holds stays
JAVA, HARMONYOS, GIT, ANDROID_SDK, ANDROID_HOME = "java", "harmonyos", "git", "android-sdk", "android-home"
BUILD_HOME, NETWORK = "build-home", "network"
# Gradle's homes (android.build.gradle_home): the one of the builds of the customer's own project, which holds the
# Gradle distributions too, and the one the box's builds of agent-written code write (never run outside the box)
GRADLE_ORIGINAL, GRADLE_BOXED = "gradle-original", "gradle-home"
WDA = "wda"  # Appium's WebDriverAgent: its source and its builds per Xcode (devices.wda)
NODE, DEVECO_CLI = "node", "deveco-cli"  # Huawei's DevEco CLI and the Node.js it runs on (toolchain.deveco_cli)
BUNDLETOOL = "bundletool"  # Google's, which makes an App Bundle given with --app into one APK (toolchain.bundletool)
OWN = (JAVA, HARMONYOS, GIT, ANDROID_SDK, ANDROID_HOME, BUILD_HOME, GRADLE_ORIGINAL, GRADLE_BOXED, NETWORK, WDA, NODE,
       DEVECO_CLI, BUNDLETOOL, DOWNLOADS)


INSTALL_LOCK = ".install.lock"  # held shared by every install while its .part or .setup-* exists; the sweep takes it
YOUNG = 60  # seconds: a .setup-* folder this new is left alone by the sweep, as scaffold.sweep does


def tools_path() -> Path:
    """The tool folder as set (or the default), before its rules: doctor checks them only once it exists. Windows:
    always <root>\\tools."""
    if config.windows_root() is not None:
        return config.default_tools_dir()
    v = config.value("tools_dir")
    p = config._absolute(v, f"tools_dir in {config.config_file()}") if v else config.default_tools_dir()
    return Path(os.path.normpath(p))


def tools_dir() -> Path:
    """The tool folder (need not exist yet), refused when it breaks a rule; reading never creates it."""
    return config.tools_dir_safe(tools_path())


SPARE = 10**9  # a download and its unpack leave this much free on the tool folder's disk
STALL = 60  # seconds without a byte before a download is killed (download.stalled says 60 s)


class Declined(Exception):
    """The user said no to a download."""


@dataclass(frozen=True)
class Tool:
    kind: str  # "java"
    version: str  # "temurin-21.0.12+7": the folder name under <tools_dir>/<kind>/
    label: str  # its text key, e.g. tool.java
    params: tuple[tuple[str, object], ...]  # the text's placeholders
    url: str
    size: int  # the publisher's size of the archive
    checksum: tuple[Literal["sha1", "sha256"], str] | None  # the publisher's (Google publishes SHA-1); None: none
    archive: Literal["tar.gz", "zip", "7z.exe", "jar"]  # 7z.exe: a self-extracting archive (Portable Git, Windows)
    unpacked: int  # an estimate for the first free-space check

    def what(self) -> str:
        return t(self.label, **dict(self.params))


def complete(folder: Path) -> bool:
    """A tool folder is used only once its marker, written last, names this folder's kind and version (a version
    may be several folders: an Android SDK package's path), and what its users need from it is there (Java: its
    program and release file): a folder damaged after the marker is replaced, never reported ready."""
    try:
        record = json.loads((folder / COMPLETE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    kind, version = (record.get("kind"), record.get("version")) if isinstance(record, dict) else (None, None)
    if not (isinstance(kind, str) and isinstance(version, str)):
        return False
    want = (kind, *version.split("/"))
    return folder.parts[-len(want):] == want and all(p.is_file() for p in paths.required(kind, version, folder))


def sweep() -> None:
    """Deletes what a killed install left (`.setup-*` folders, the `.downloads/` folder) before any free-space check.
    Two settings folders can share one tool folder, so it runs only while no install anywhere holds the
    tool folder's install lock, and leaves a `.setup-*` folder younger than a minute alone."""
    from harmonify.agent.hmfy import locks

    try:
        root = tools_dir()
    except config.ConfigError:  # doctor says why
        return
    if not root.is_dir():
        return
    try:
        # nothing to sweep: no lock file either, so a new tool folder stays empty (Windows makes an empty one private)
        with os.scandir(root) as it:
            if not any(e.name.startswith(".setup-") or e.name == DOWNLOADS for e in it):
                return
        # on the resolved folder: a tool folder that is a link (or junction) to another disk is the user's choice
        with locks.lock(root.resolve() / INSTALL_LOCK, "sweeping the tool folder", wait=0):
            left = [e.name for e in os.scandir(root) if e.name.startswith(".setup-")]
            for name in left:
                with contextlib.suppress(OSError):  # gone meanwhile, or the free-space check says what is left
                    if time.time() - os.lstat(root / name).st_mtime >= YOUNG:
                        files.remove_tree(root / name)  # a link is removed itself, never followed
            with contextlib.suppress(OSError):
                files.remove_tree(root / DOWNLOADS)  # scratch only; a link there is removed, its target untouched
    except OSError:  # a lock file harmonify can't open: nothing is deleted
        pass
    except SystemExit:  # BUSY: another harmonify is installing into this folder
        pass


def get(url: str, what: str, limit: int = 1 << 20, timeout: float = 15) -> bytes:
    """A publisher's record of its downloads (at most `limit` bytes), fetched in the download child within
    `timeout` seconds; ConfigError.keyed download.failed naming `what` otherwise."""
    from harmonify.system import network
    from harmonify.toolchain import fetch

    try:  # the proxy only: no tool folder is made before the user said yes
        r = subprocess.run([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.toolchain.fetch", str(limit)],
                           env=network.child_env(dict(os.environ), certificates=False), input=url.encode() + b"\n",
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:  # this process's timer, or (below) the child's socket's: said the same
        raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.no_answer")) from None
    if r.returncode == fetch.STALLED:
        raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.no_answer"))
    if r.returncode:
        why = (r.stderr.decode(errors="replace").strip().splitlines() or [f"exit {r.returncode}"])[-1]
        raise config.ConfigError.keyed("download.failed", what=what, why=why)
    return r.stdout


def size_of(url: str, what: str, timeout: float = 15) -> int:
    """The file's size as the server says it (a HEAD request in the download child, within `timeout` seconds);
    ConfigError.keyed download.failed naming `what` otherwise. For a publisher that records no size (Gradle)."""
    from harmonify.system import network
    from harmonify.toolchain import fetch

    try:
        r = subprocess.run([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.toolchain.fetch", "--size"],
                           env=network.child_env(dict(os.environ), certificates=False), input=url.encode() + b"\n",
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:  # this process's timer, or (below) the child's socket's: said the same
        raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.no_answer")) from None
    if r.returncode == fetch.STALLED:
        raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.no_answer"))
    if r.returncode:
        why = (r.stderr.decode(errors="replace").strip().splitlines() or [f"exit {r.returncode}"])[-1]
        raise config.ConfigError.keyed("download.failed", what=what, why=why)
    return int(r.stdout)


def size(n: float, up: bool = False) -> str:
    from harmonify.migration import scaffold  # not at import: hmfy reaches this package through config

    return scaffold.size(n, up)


def _room(what: str, root: Path, need: int) -> None:
    free = shutil.disk_usage(host.existing(root)).free
    if need > free:
        raise config.ConfigError.keyed("download.space", what=what, need=size(need, up=True), folder=root,
                                       free=size(free))


def _progress(text: str) -> None:
    if sys.stdout.isatty():  # redrawn in place; a log or pipe gets only the lines before and after
        sys.stdout.write("\r\x1b[K" + text)
        sys.stdout.flush()


def _next(lines: queue.Queue[str | None]) -> str | None:
    """The download child's next line; queue.Empty after STALL seconds without one. Windows: in system.SLICE steps,
    so a stop's handler runs within one (a wait of the C library isn't interrupted there)."""
    if os.name != "nt":
        return lines.get(timeout=STALL)
    end = time.monotonic() + STALL
    while True:
        try:
            return lines.get(timeout=min(system.SLICE, max(end - time.monotonic(), 0.0)))
        except queue.Empty:
            if time.monotonic() >= end:
                raise


def _fetch(tool: Tool, part: Path, what: str) -> Path:
    """Downloads `tool` into `part` through the child; the archive's path once its size and checksum matched. Killed
    on Ctrl+C, a stop, or STALL seconds without a byte, its `.part` deleted. The child and this process both wait
    STALL: whichever runs out first, the stall is said the same way (the child's exit fetch.STALLED)."""
    from harmonify.system import network
    from harmonify.toolchain import fetch

    algo, want = tool.checksum or ("none", "")  # none: a publisher without one (a Gradle mirror); the size still
    url = network.mirror(tool.url)  # the China download server when on; the checksum stays the publisher's
    # -X utf8: the child's output in UTF-8 on every OS (Windows' pipes default to the ANSI code page; -I ignores
    # PYTHONIOENCODING). The address on its stdin, never its command line (fetch)
    proc = subprocess.Popen([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.toolchain.fetch", str(part),
                             str(tool.size), f"{algo}:{want}", str(STALL)],
                            env=network.child_env(dict(os.environ), certificates=False),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                            errors="replace")
    with proc:  # its pipes closed on every path
        assert proc.stdin is not None
        with contextlib.suppress(OSError):  # a child gone already: its exit code says why
            proc.stdin.write(url + "\n")
            proc.stdin.close()
        lines: queue.Queue[str | None] = queue.Queue()

        def read() -> None:
            assert proc.stdout is not None
            with contextlib.suppress(ValueError, OSError):  # closed under it once the child was killed
                for line in proc.stdout:
                    lines.put(line)
            lines.put(None)

        threading.Thread(target=read, daemon=True).start()
        drawn = False
        try:
            while (line := _next(lines)) is not None:
                _progress(t("download.progress", what=what, done=size(int(line)), size=size(tool.size, up=True)))
                drawn = True
        except BaseException as e:  # a stall, Ctrl+C, a stop
            proc.kill()
            proc.wait()
            part.unlink(missing_ok=True)
            if isinstance(e, queue.Empty):
                raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.stalled")) from None
            raise
        finally:
            if drawn and sys.stdout.isatty():
                print()
        code = proc.wait()
        assert proc.stderr is not None
        if code == 2 and url != tool.url:  # never a silent fallback to the public server
            raise config.ConfigError.keyed("network.mirror_mismatch", file=url.rsplit("/", 1)[-1])
        if code == 2:
            raise config.ConfigError.keyed("download.checksum", what=what)
        if code == fetch.STALLED:  # the child's own timer ran out first: the same stall, never the socket's words
            raise config.ConfigError.keyed("download.failed", what=what, why=Key("download.stalled"))
        if code:
            why = (proc.stderr.read().strip().splitlines() or [f"exit {code}"])[-1]
            raise config.ConfigError.keyed("download.failed", what=what, why=why)
    return part.with_name(part.name.removesuffix(".part"))


def install(tool: Tool, *, ask: Callable[[str], bool], local: Path | None = None,
            verify: Callable[[Path], None] | None = None, asked: bool = False,
            broken: Callable[[Path], bool] | None = None) -> Path:
    """Downloads and unpacks `tool` into `<tools_dir>/<kind>/<version>/`; that folder. The caller holds the shared
    lock. An existing complete folder is returned at once; else: the sweep, the free-space check, the question (`ask`
    gets its text; with `auto_download` on a line says so instead; `asked`: the caller asked for a set of tools at
    once, so neither), the download and its checksum. `local`: an archive already on disk, only read. `broken`: a
    complete folder it finds broken is deleted under the version lock and installed again. Raises Declined, or
    ConfigError.keyed with the download texts."""
    root = tools_dir()
    final = root / tool.kind / tool.version
    if complete(final) and not (broken and broken(final)):
        return final
    sweep()
    what = tool.what()
    _room(what, root, (0 if local else tool.size) + tool.unpacked + SPARE)
    if local is None and not asked:
        shown = size(tool.size, up=True)
        if config.get("auto_download")[0] == "on":
            print(t("download.auto", what=what, size=shown), flush=True)
        elif not ask(t("download.ask", what=what, size=shown, folder=root)):
            raise Declined
    own = root == config.default_tools_dir()  # harmonify's own folder (Windows makes one of those private)
    if own:
        config.config_dir()  # made private first: private_dir makes only its own folder private
    config.private_dir(root, "tools", own=own)
    from harmonify.agent.hmfy import locks

    with contextlib.ExitStack() as held:
        held.enter_context(locks.lock(root.resolve() / INSTALL_LOCK, f"installing {tool.kind} {tool.version}",
                                      wait=60, shared=True))  # resolved: as in sweep()
        for name in (DOWNLOADS, tool.kind):  # harmonify's own folders: a link planted there is removed, not followed
            if files.is_link(root / name):
                files.remove_tree(root / name)
        # one install of this version at a time, from whichever settings folder shares the tool folder
        held.enter_context(_version_lock(config.private_dir(final.parent, own=True) / f".{final.name}.lock",
                                         f"installing {tool.kind} {tool.version}"))
        if complete(final):  # the other one finished it, or an earlier install that `broken` finds broken: redone
            if broken is None or not broken(final):
                return final
            # under the build lock too (version lock, then build lock: no path takes them the other way), so another
            # migrate's running build never loses the folder it builds with
            from harmonify.toolchain import hvigor

            build_lock = hvigor.build_lock()
            try:
                with locks.lock(build_lock, f"installing {tool.kind} {tool.version}", wait=VERSION_WAIT):
                    files.remove_tree(final)
            except SystemExit as e:  # BUSY: another harmonify's build held it all along
                if isinstance(e, config.ConfigError):
                    raise
                holder = build_lock.read_text(encoding="utf-8", errors="replace").strip() or build_lock.name
                raise config.ConfigError.keyed("lock.busy", holder=holder) from None
            except OSError as e:  # a file in it still in use (Windows): said, never a traceback
                raise config.unwritable(final, e) from None
        if local is None:
            downloads = config.private_dir(root / DOWNLOADS, own=True)
            stem = f"{tool.kind}-{tool.version.replace('/', '_')}.{tool.archive}."
            for name in os.listdir(downloads):  # a killed install's of this version (the lock is ours now)
                if name.startswith(stem) and name.endswith(".part"):
                    with contextlib.suppress(OSError):  # one still open on Windows: left for the next sweep
                        (downloads / name).unlink(missing_ok=True)
            # its own name: a killed harmonify's child, alive up to a second more, deletes or renames only its own
            part = downloads / f"{stem}{secrets.token_hex(4)}.part"
            archive = _fetch(tool, part, what)
        else:
            archive = local  # only read: never moved, renamed, deleted or copied
            if tool.checksum is not None and _digest(local, tool.checksum[0]) != tool.checksum[1].lower():
                raise config.ConfigError.keyed("download.checksum", what=what)
        try:
            _unpack(tool, archive, root, final, what, verify)
        finally:
            if local is None:
                archive.unlink(missing_ok=True)
    if local is None:  # an import's caller says it is ready in its own words
        print(t("download.done", what=what, folder=final), flush=True)
    return final


VERSION_WAIT = 1800  # seconds another harmonify's download of the same tool is waited for


@contextlib.contextmanager
def _version_lock(path: Path, what: str) -> Iterator[None]:
    """The tool version's own lock; while another harmonify holds it, a line says so and harmonify waits up to
    VERSION_WAIT, then gives up with download.busy."""
    from harmonify.agent.hmfy import locks

    try:
        lock = locks.lock(path, what, wait=0)
        lock.__enter__()
    except SystemExit:  # BUSY: another harmonify is downloading it
        print(t("download.waiting"), flush=True)
        try:
            lock = locks.lock(path, what, wait=VERSION_WAIT)
            lock.__enter__()
        except SystemExit:
            raise config.ConfigError.keyed("download.busy") from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


@contextlib.contextmanager
def _reading(what: str, writing: Path | None = None) -> Iterator[None]:
    """Reading an untrusted archive (and, with `writing`, unpacking it into that folder): whatever it raises (a
    crafted member can make zipfile, tarfile or a decompressor raise nearly anything) is a damaged download, never a
    traceback. Not ours to turn: Unsafe, ConfigError, a stop, and a full disk, which keeps its own text. A write the
    folder refuses (permission, read-only) is the folder's fault, said as such."""
    try:
        yield
    except unpack.Unsafe:
        raise
    except Exception as e:  # noqa: BLE001 - the archive boundary
        if isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT):
            raise
        if writing is not None and isinstance(e, OSError) and e.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise config.unwritable(writing, e) from None  # reading never says these
        raise config.ConfigError.keyed("download.failed", what=what, why=type(e).__name__) from None


SFX_TIMEOUT = 900  # seconds a self-extracting archive gets to unpack


def _self_extract(archive: Path, folder: Path, what: str) -> None:
    """A self-extracting 7-Zip archive (Portable Git) unpacks itself: run with `-o<folder> -y`, no installer, nothing
    in the registry. Windows starts it only under a `.exe` name, so the download is renamed (files.replace
    retries while a scanner holds it) and deleted afterwards; one still open is left for the sweep, which empties
    `.downloads`. Downloads only (an archive given as `local` is never renamed)."""
    exe = archive.with_name(archive.name + ".exe")
    files.replace(archive, exe)
    try:
        r = subprocess.run([str(exe), f"-o{folder}", "-y"], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=SFX_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise config.ConfigError.keyed("download.failed", what=what, why=type(e).__name__) from None
    finally:
        with contextlib.suppress(OSError):
            exe.unlink(missing_ok=True)
    if r.returncode:
        raise config.ConfigError.keyed("download.failed", what=what, why=f"exit {r.returncode}")


def _unpack(tool: Tool, archive: Path, root: Path, final: Path, what: str,
            verify: Callable[[Path], None] | None) -> None:
    """Unpacks into a hidden `.setup-*` folder, strips the archive's single top folder, runs `verify`, writes the
    marker last and renames the tool's folder into place. Anything failing deletes the `.setup-*` folder; a kill
    leaves it for the next sweep."""
    try:
        if tool.archive == "zip":
            with _reading(what), zipfile.ZipFile(archive) as z:
                infos = z.infolist()
            _room(what, root, sum(i.file_size for i in infos) + SPARE)  # exact now, replacing the estimate
            deepest = max((len(i.filename) for i in infos), default=0)
            if sys.platform == "win32" and len(str(final)) + 1 + deepest >= 260 and not host.long_paths():
                raise config.ConfigError.keyed("download.too_long", what=what, folder=root)
        setup = Path(tempfile.mkdtemp(prefix=f".setup-{tool.kind}-", dir=root))
        try:
            if tool.archive == "7z.exe":
                _self_extract(archive, setup, what)
            elif tool.archive == "jar":  # run as it is: copied, never renamed (an archive given as `local` is only read)
                shutil.copyfile(archive, setup / f"{tool.kind}.jar")
            else:
                with _reading(what, writing=root):
                    (unpack.unzip if tool.archive == "zip" else unpack.untar)(archive, setup)
            top = os.listdir(setup)
            home = setup / top[0] if len(top) == 1 and (setup / top[0]).is_dir() else setup
            if verify is not None:
                verify(home)
            if missing := [p for p in paths.required(tool.kind, tool.version, home) if not p.is_file()]:
                raise config.ConfigError.keyed("download.failed", what=what,
                                               why=f"{missing[0].relative_to(home)} is missing from it")
            if hasattr(os, "sync"):  # POSIX: every unpacked file on disk before the marker says complete
                os.sync()
            record = {"kind": tool.kind, "version": tool.version, "checksum": tool.checksum}
            files.atomic_write(home / COMPLETE, json.dumps(record).encode(), mode=0o600, prefix=".complete-")
            config.private_dir(final.parent, own=True)
            if os.path.lexists(final):  # an incomplete one (no marker): never used, replaced
                files.remove_tree(final)
            files.replace(home, final)
            files.fsync_dir(final.parent)
        finally:
            with contextlib.suppress(OSError):
                files.remove_tree(setup)  # gone already when it was the tool's folder itself
    except unpack.Unsafe:
        raise config.ConfigError.keyed("download.unsafe", what=what) from None
    except OSError as e:
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            free = shutil.disk_usage(host.existing(root)).free
            raise config.ConfigError.keyed("download.space", what=what, need=size(tool.unpacked + SPARE, up=True),
                                           folder=root, free=size(free)) from None
        raise
