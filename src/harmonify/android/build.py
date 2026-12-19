"""Step 3, the Android build: for a migration without `--apk`, harmonify builds the original app's debug APK from its
own copy of the project (`build-copy/`) with its own Gradle and the Java and Android SDK parts it needs. `run` is one
Gradle build; `step3` is the step: the build, what a failure means, and the source-only fallback.

Nothing on the computer changes: the user's Java, Android SDK, ~/.gradle and project are only read. The user's
gradle.properties and repository logins reach Gradle as a temporary private gradle.properties in harmonify's own
Gradle home, never on a command line, deleted when the build ends."""

from __future__ import annotations

import collections
import contextlib
import functools
import io
import itertools
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Literal

from harmonify import config, masking, messages, terminal, toolchain
from harmonify.agent.hmfy import locks
from harmonify.android import needs as needs_mod
from harmonify.android import repos
from harmonify.android.project import MISSING, Linked, _modules, scan, snapshot
from harmonify.android.withhold import _properties, secret_name
from harmonify.messages import t
from harmonify.migration import attention, layout, log, pause, records, scaffold, secrets
from harmonify.migration import git_history
from harmonify.migration.layout import Migration
from harmonify.system import box, disk, files, network
from harmonify.system.box import denials
from harmonify.system import env as system_env
from harmonify.toolchain import android_sdk, gradle, hvigor, java, temurin

LOG = log.logger("android-build")
MINUTES = 90  # one Gradle build at most
DISK_EVERY = 60  # seconds between two free-space checks during a build
ROUNDS = 5  # install rounds for parts a failure names
KEEP_LINES = 4000  # of a build's output, for the judgement and the report
SAID_LINES = 200  # of a build's output naming a refusal, for its record (denials)
ORIGINAL_APK = "original-app.apk"
ORIGINAL_APP = "original-app.app"  # an iOS app's original: the Simulator's .app folder
PROPS = "gradle.properties"
AGENT_OUTPUT = ".harmonify/build-output.txt"  # in build-copy/: the build-fix agent reads it
NO_SPACE = ("No space left on device", "There is not enough space on the disk")
CONNECT = re.compile(r"UnknownHostException|Could not resolve host|Connection refused|connect timed out|Connect timed out"
                     r"|Network is unreachable|No route to host|Connection reset|Read timed out|timed out|"
                     r"Could not (?:GET|HEAD|resolve)", re.I)
URL_HOST = re.compile(r"https?://([A-Za-z0-9.-]+(?::\d+)?)")
ACCESS = re.compile(r"'(https?://[^'\s]+)'[^\n]*?(?:Received status code|status code) (401|403)")
NO_TASK = re.compile(r"Task '[^']+' not found in (?:root )?project|Cannot locate tasks that match|"
                     r"project '[^']*' not found in (?:root )?project")
DEFAULT_HOSTS = ("repo.maven.apache.org", "dl.google.com")
# the source-only endings a continue can reopen, with the status line saying how
REOPEN = {"access": "fallback.reopen", "licence": "fallback.reopen.licence", "parts": "fallback.reopen.parts",
          "intel_macos": "fallback.reopen.intel_macos", "no_java_macos": "fallback.reopen.no_java_macos",
          "xcode_old": "fallback.reopen.xcode_old", "no_tuist": "fallback.reopen.no_tuist"}
# the endings nobody else can fix for the user: the build failed and the AI's fix gave up, made no progress or couldn't
# run. The run waits for the user's choice there; the others keep their own way forward
ASK = ("cannot", "no_progress", "failed")
Kind = Literal["ok", "parts", "licence", "access", "network", "unreachable", "no-task", "intel", "failed"]
# macOS: a program built for Intel Macs only (an old aapt2 or protoc) on a Mac without Rosetta (errno 86); the program
# named on the same line: Java's form, then a shell's (from a token's start: no rescan of a long line). Ending at once
# saves an AI round on it; a continue builds the saved copy again once Rosetta is installed (REOPEN)
BAD_CPU = re.compile(r'Cannot run program "([^"\n]+)"[^\n]{0,200}?Bad CPU type|(?<![^\s:])([^\s:]+): Bad CPU type in '
                     r'executable')


class DiskFull(Exception):
    """A disk the build writes to is almost full: the run's resumable disk-full stop, never a fallback."""

    def __init__(self, path: Path, free: int):
        super().__init__(f"{path}: {free} bytes free")
        self.path, self.free = path, free


@dataclass(frozen=True)
class Tools:
    """What one build runs with, resolved before it starts: the distribution, the chosen JDK, every JDK the
    toolchains may pick from, the SDK root and whose it is."""
    dist: Path
    jdk: Path
    jdks: tuple[Path, ...]
    sdk: Path
    sdk_owner: str  # "yours" | "harmonify"
    java: int


@dataclass
class Result:
    ok: bool
    kind: Kind = "failed"
    log: Path | None = None
    apk: Path | None = None
    host: str = ""
    parts: tuple[str, ...] = ()
    licence: str = ""
    summary: str = ""  # the failure's error lines, masked
    text: str = field(default="", repr=False)  # the output's last lines, masked: what the judgement reads
    code: str = ""  # 401 / 403 for access
    tool: str = ""  # intel: the program's name
    agent: str = field(default="", repr=False)  # the error lines as the build-fix agent sees them


def _escape(s: str, key: bool = False) -> str:
    """A properties file key or value as Java's Properties.load reads it back."""
    out = []
    for i, c in enumerate(s):
        if c == "\\":
            out.append("\\\\")
        elif c in "\t\n\r\f":
            out.append({"\t": "\\t", "\n": "\\n", "\r": "\\r", "\f": "\\f"}[c])
        elif c in "=:#!" or (c == " " and (key or i == 0)):
            out.append("\\" + c)
        elif ord(c) > 0xFF:  # \uXXXX per UTF-16 unit (a character past U+FFFF is two)
            units = c.encode("utf-16-be")
            out.append("".join(f"\\u{int.from_bytes(units[j:j + 2], 'big'):04x}" for j in range(0, len(units), 2)))
        else:
            out.append(c)
    return "".join(out)


def properties_text(user: dict[str, str], logins: dict[str, str]) -> bytes:
    """The temporary gradle.properties: the user's file and the start's repository logins after it (a later key
    wins). Latin-1 with escapes, as Java reads it."""
    lines = [f"{_escape(k, True)}={_escape(v)}" for k, v in user.items()]
    lines += [f"{_escape(k, True)}={_escape(v)}" for k, v in logins.items()]
    return ("\n".join(lines) + "\n").encode("latin-1", "backslashreplace")


def init_scripts(home: Path) -> list[Path]:
    """The user's init scripts in Gradle's own order (init.gradle(.kts), then init.d/ by name): passed as `-I`, since
    harmonify's own Gradle home replaces the user's."""
    found = [p for p in (home / "init.gradle", home / "init.gradle.kts") if p.is_file()]
    with contextlib.suppress(OSError):
        found += sorted(p for p in (home / "init.d").iterdir() if p.suffix in (".gradle", ".kts") and p.is_file())
    return found


# the prefix of a user's init script copied into harmonify's init.d (user_inits): it sorts before harmonify's own
# (harmonify-network), which Gradle runs in name order, so harmonify's still has the last word as after `-I`
COPIED = "0-user-"


def user_inits(user_home: Path, home: Path) -> list[Path]:
    """The user's init scripts for `-I`. Windows: one whose path Java can't read on its command line (a profile name
    outside the ANSI code page: Gradle then says the script doesn't exist) is copied instead into harmonify's Gradle
    home's init.d, which Gradle runs by itself, named to keep the user's order before harmonify's own script;
    private, deleted after the build and by `sweep`."""
    passed = []
    for n, p in enumerate(init_scripts(user_home)):
        if config.java_unreadable(p):
            files.atomic_write(home / "init.d" / f"{COPIED}{n:02d}.{p.name}", p.read_bytes(), mode=0o600,
                               prefix=f".{COPIED}")
        else:
            passed.append(p)
    return passed


def drop_copies(home: Path) -> None:
    with contextlib.suppress(OSError):
        for name in os.listdir(home / "init.d"):
            if name.startswith((COPIED, f".{COPIED}")):
                files.unlink_beneath(home / "init.d", name)


def gradle_home(boxed: bool = False) -> Path:
    """harmonify's Gradle home in the tool folder: the one of the builds of the customer's own project, or (`boxed`)
    the one the box's builds of agent-written code write. Two homes, so nothing such a build could write is ever run
    outside the box."""
    return toolchain.tools_dir() / (toolchain.GRADLE_BOXED if boxed else toolchain.GRADLE_ORIGINAL)


def _ro_cache(boxed: bool) -> Path | None:
    """Gradle's read-only dependency cache: the user's own Gradle home's; a boxed build's is first what the builds
    of the customer's own project fetched, so it downloads only what the agent's changes add."""
    for caches in (*((gradle_home() / "caches",) if boxed else ()), repos.user_home() / "caches"):
        if (caches / "modules-2").is_dir():
            return caches
    return None


def sweep() -> None:
    """The start sweep: the temporary gradle.properties (and its temp files) and the copied init scripts a
    killed build left in harmonify's Gradle home; never through a link."""
    try:
        homes = gradle_home(), gradle_home(boxed=True)
    except config.ConfigError:
        return
    for home in homes:
        _drop_secrets(home)
        drop_copies(home)  # a killed build's copies of the user's init scripts (they may hold repository logins)
    with contextlib.suppress(OSError):  # old distributions in the boxed home, which no build runs
        files.remove_tree(homes[1], "wrapper")


def _drop_secrets(home: Path) -> None:
    if not os.path.isdir(home) or os.path.islink(home):
        return
    try:
        names = os.listdir(home)
    except OSError:
        return
    for name in names:
        if name == PROPS or name.startswith(f".{PROPS}."):
            files.unlink_beneath(home, name)


def task_name(variant: str, module: str) -> str:
    return f"{module.rstrip(':')}:assemble{variant[:1].upper()}{variant[1:]}" if module != ":" else \
        f":assemble{variant[:1].upper()}{variant[1:]}"


def gradle_args(tools: Tools, task: str, inits: list[Path], *, watch: bool = True) -> list[str]:
    """Gradle's command (never a secret on it): no daemon, AGP's own SDK download off, Kotlin compiled in
    Gradle's process, the toolchains limited to the JDKs harmonify found. Plain output: --console=plain, or
    before Gradle 2.3 (which added it) --no-color, the option it replaced. `watch` False: Gradle's file-system
    watching off (a Gradle older than the property ignores it)."""
    nums = tuple(int(n) for n in re.findall(r"\d+", gradle.folder_version(tools.dist))[:2])
    plain = "--no-color" if nums and nums < (2, 3) else "--console=plain"
    return [str(gradle.program(tools.dist)), "--no-daemon", plain,
            *(a for p in inits for a in ("-I", str(p))),
            "-Pandroid.builder.sdkDownload=false", "-Pkotlin.compiler.execution.strategy=in-process",
            "-Porg.gradle.java.installations.paths=" + ",".join(map(str, tools.jdks)),
            "-Porg.gradle.java.installations.auto-download=false", *(() if watch else ("-Dorg.gradle.vfs.watch=false",)),
            *task.split()]  # "x:tasks --all": two arguments


def build_env(tools: Tools, home: Path, creds: repos.Creds, ro_cache: Path | None) -> dict[str, str]:
    """The Gradle process's own variables, over the allowed environment."""
    out = {"JAVA_HOME": str(tools.jdk), "GRADLE_USER_HOME": str(home), "ANDROID_HOME": str(tools.sdk),
           "ANDROID_SDK_ROOT": str(tools.sdk), "ANDROID_USER_HOME": str(home / "android" / ".android"),
           "ANDROID_SDK_HOME": str(home / "android"),
           "JAVA_TOOL_OPTIONS": "-Duser.language=en"}  # javac's and the JVMs' messages in the English judge() reads
    if ro_cache is not None:
        out["GRADLE_RO_DEP_CACHE"] = str(ro_cache)
    return out


class _Lines(io.StringIO):
    """stdout while step 3 downloads: each line to the log (the live screen owns the terminal)."""

    def write(self, text: str) -> int:
        if line := text.strip("\r\n"):
            LOG.info(line)
        return len(text)


def _reader(stream, out: IO[str], keep: collections.deque, mask: masking.Mask, agent: IO[str] | None = None,
            shown: collections.deque | None = None, said: list[str] | None = None,
            back: Callable[[str], str] = str, left_out: Callable[[str], bool] | None = None,
            seen: Callable[[str], None] | None = None) -> None:
    """The build's output, a line at a time, masked into its log file `out` (closed at the end) and kept for the
    judgement (in a worker thread, so the main thread waits in 1 s steps and Ctrl+C or a low disk reach it).
    `agent`: the build-fix agent's build-output.txt, which gets each line with the values of files the agent may read
    kept, except the lines `left_out` names (the log keeps them); `shown` keeps those lines for its reply;
    `said`: its lines naming a refusal (denials.SAID); `back`: each line's paths as harmonify names them; `seen`:
    each line before masking, for a caller that reads the output itself."""
    with out as f:
        for raw in stream:
            text = back(raw.decode("utf-8", "replace").rstrip("\r\n"))
            if seen is not None:
                seen(text)
            line = mask.text(text)
            f.write(line + "\n")
            keep.append(line)
            if said is not None and len(said) < SAID_LINES and denials.SAID.search(line):
                said.append(line)
            if agent is not None and shown is not None and not (left_out is not None and left_out(text)):
                readable = mask.text(text, keep={"project-readable"})
                with contextlib.suppress(OSError):
                    agent.write(readable + "\n")
                shown.append(readable)


ERRORS = re.compile(r"\* What went wrong|FAILURE:|\s*(?:e:|error:|ERROR)")  # a Gradle failure's error lines


def _summary(lines: list[str], errors: re.Pattern[str] = ERRORS) -> str:
    """A failure's error lines (`errors` matched at a line's start): Gradle's "What went wrong" block, the
    compiler's errors."""
    keep: list[str] = []
    for i, line in enumerate(lines):
        if errors.match(line):
            keep += lines[i:i + 6]
    return "\n".join(dict.fromkeys(keep))[-4000:] or "\n".join(lines[-30:])


def run(m: Migration, run: object, variant: tuple[str, str], creds: repos.Creds, mask: masking.Mask, *,
        tools: Tools, ro_cache: bool = True, task: str | None = None, agent_out: bool = False) -> Result:
    """One Gradle build under the shared build lock (one heavy build at a time on this computer), the temporary
    settings file written and deleted while it is held. See _run."""
    with locks.lock(hvigor.build_lock(), "android build", wait=MINUTES * 60):
        return _run(m, run, variant, creds, mask, tools=tools, ro_cache=ro_cache, task=task, agent_out=agent_out)


def _run(m: Migration, run: object, variant: tuple[str, str], creds: repos.Creds, mask: masking.Mask, *,
         tools: Tools, ro_cache: bool = True, task: str | None = None, agent_out: bool = False) -> Result:
    """One Gradle build of build-copy/ (`variant`: (module, variant); `task` instead: another task, the task list).
    `run`: the migration's processes.Run (its `build` unit ends with the run). harmonify's Gradle home with the
    user's whole gradle.properties and init scripts. A low disk raises DiskFull. `agent_out`: the
    build-fix agent's build, its output also in build-copy/.harmonify/build-output.txt (written through
    files.open_beneath)."""
    copy, n = m.build_copy, 1 + sum(r.get("type") == "android-build" for r in records.read(m))
    boxed = _must_box(m)  # read once: the Gradle home, the cache and the start all follow it
    home = gradle_home(boxed)
    user_home = repos.user_home()
    user = repos.user_properties()
    for k, v in user.items():  # the settings that look like secrets, and every login the project reads
        if secret_name(k) or any(k == n2 for r in creds.repos for _, n2 in r.names):
            mask.add("secret.what.project", v, "gradle", entry=k, file=str(user_home / PROPS))
    for k, v in [*creds.props.items(), *creds.env.items()]:
        mask.add("secret.what.project", v, "store", entry=k,
                 file=next((r.file for r in creds.repos if any(k == n2 for _, n2 in r.names)), "build.gradle"))
    ro = _ro_cache(boxed) if ro_cache else None
    if (low := disk.low(_disks(m))):
        raise DiskFull(*low[0])
    config.private_dir(home, own=True)
    _daemon_jvm(copy)
    env_vars = build_env(tools, home, creds, ro)
    argv_task = task or task_name(variant[1], variant[0])
    logs = m.logs / f"android-build-{n}.log"
    files.make_beneath(m.data, m.logs.relative_to(m.data))
    started = time.time()
    try:
        _drop_secrets(home)
        files.make_beneath(home, "android/.android")
        files.remove_tree(home, "init.d")
        files.make_beneath(home, "init.d")
        from harmonify.toolchain import gradle_network

        gradle_network.prepare(home, copy, tools.jdk)
        inits = user_inits(user_home, home)
        # macOS's build box closes FSEvents: Gradle's watcher would print the refusal into the log the build-fix
        # agent reads, and with --no-daemon it serves no next build
        argv = gradle_args(tools, argv_task, inits, watch=not boxed or sys.platform != "darwin")
        # harmonify's own Gradle variables win over a login the project names alike (in any case: Windows)
        own = {k.upper() for k in env_vars}
        logins = {k: v for k, v in creds.env.items() if k.upper() not in own}
        proc_env = network.child_env(system_env.allowed()) | logins | env_vars
        files.atomic_write(home / PROPS, properties_text(user, creds.props), mode=0o600, prefix=f".{PROPS}.")
        if not boxed:  # the customer's own project: built as their own Gradle builds it, with their environment
            _local_properties(copy, tools.sdk)
            return _process(m, run, argv, logs, started, mask, policy=box.Policy(env=proc_env, cwd=copy), boxed=False)
        agent = None
        if agent_out:
            agent = agent_output(copy)
        policy = gradle_box(m, tools, home, proc_env, [*inits, *([ro] if ro else [])])
        # what the box's programs see (box.seen): on Windows its folders on letters of their own, as hvigor's are, so
        # gradle.bat starts through cmd and Java's paths resolve; the policy keeps naming the real folders
        folders = [p for p in (*policy.ro, *policy.rw) if os.path.isdir(p)]
        with box.seen(p for p in folders if not any(p != o and Path(p).is_relative_to(o) for o in folders)) as at:
            _local_properties(copy, at(tools.sdk))
            # the Node bridge (at.env: node_box.js, HARMONIFY_DRIVES) for every node a Gradle task starts, as hvigor's;
            # its NODE_OPTIONS before any the build already has
            env, bridge = {k: at.text(v) for k, v in policy.env.items()}, at.env()
            if node := " ".join(x for x in (bridge.get("NODE_OPTIONS", ""), env.get("NODE_OPTIONS", "")) if x):
                bridge["NODE_OPTIONS"] = node
            policy = replace(policy, cwd=at(policy.cwd), env=env | bridge)
            try:
                return _process(m, run, [at.text(a) for a in argv], logs, started, mask, agent, policy=policy,
                                back=at.back, view=at)
            finally:
                if agent is not None:
                    agent.close()
    finally:
        _drop_secrets(home)
        drop_copies(home)


JAVA_HOME_DIR = "user-home"  # in the Gradle home: Java's user.home in macOS's build box (gradle_box)


def gradle_box(m: Migration, tools: Tools, home: Path, env: dict[str, str], extra: list[Path]) -> box.Policy:
    """The build box of a Gradle build of build-copy/ (code the build-fix agent may have written): it reads the
    tools, Java and `extra` (the user's init scripts and read-only Gradle cache), writes build-copy/ and harmonify's
    Gradle home, and reaches only the public repositories, the Gradle site and the private hosts the ORIGINAL
    project names (never one the agent added), through harmonify's proxy; with China servers on, harmonify's own
    mirrors. Port 443, or the port a repository URL of the original names (an http:// one gets plain HTTP)."""
    mirrors = network.mirror_hosts() if network.china() else ()
    hosts = tuple(dict.fromkeys([*repos.PUBLIC, "services.gradle.org", *mirrors, *repos.hosts(m.original, box=True)]))
    # the project's Git history without file contents: build-copy/.git names it, for a build script that runs
    # git; read only, and left out when there is none (a box leaves out a path that doesn't exist)
    ro = (tools.jdk, *tools.jdks, tools.sdk, tools.dist, toolchain.tools_dir() / "network", *extra,
          *git_history.history_reads(m))
    own = box.own_temp(home / "tmp", box.like_main(env, {}, keep_secrets=True))  # main's, with its repository logins
    own |= git_history.BOX_GIT_ENV  # a build script's git: the repository's config only, never the user's (out of the box)
    if sys.platform == "darwin":  # JGit (grgit, axion) reads ~/.gitconfig and ~/.config/jgit under Java's user.home,
        # which macOS's box refuses (JGit stops there): a home of the build's own, empty for each build, so nothing
        # one build writes there reaches the next; the real home is out of the box all the same
        files.remove_tree(home, JAVA_HOME_DIR)
        files.make_beneath(home, JAVA_HOME_DIR)
        own["JAVA_TOOL_OPTIONS"] = f'{own["JAVA_TOOL_OPTIONS"]} "-Duser.home={home / JAVA_HOME_DIR}"'
    if sys.platform == "win32" and (git := git_history.git_program()) is not None:  # setup's Portable Git: not on PATH
        own["PATH"] = os.pathsep.join(filter(None, (str(git.parent), own.get("PATH"))))
        ro += (git.parent.parent,)
    # the output folders the build-fix agent's boxes hide, bound to themselves (Linux): build code may empty one but
    # never remove or rename it, which would end the hiding in a command box already running
    outs = [p for rel in sorted(snapshot(m.build_copy).outputs)
            if (p := m.build_copy / rel).is_dir() and not files.is_link(p)]
    # loopback: Gradle's daemon (forked even with --no-daemon when the project's JVM settings differ) and its workers
    return box.Policy(ro=ro, rw=(m.build_copy, *outs, home, *git_history.history_writes(m)), net="fetch", hosts=hosts,
                      cwd=m.build_copy, env=own,
                      loopback=True)


def agent_output(copy: Path) -> IO[str]:
    """build-copy/.harmonify/build-output.txt opened empty for writing, through files.open_own: never through a link,
    a planted hard link or FIFO."""
    return os.fdopen(files.open_own(copy, AGENT_OUTPUT, mode=0o644), "w", encoding="utf-8", errors="replace")


def _disks(m: Migration) -> list[Path]:
    from harmonify.migration import agent_loop

    return agent_loop.disks(m.folder.parent)


def _local_properties(copy: Path, sdk: Path) -> None:
    """build-copy/local.properties' sdk.dir names the SDK this build uses, rewritten before every build; its other
    lines are kept. Windows: escaped (`C\\:\\\\Users\\\\…`). Read and replaced through files.read_beneath and
    replace_beneath: build-copy/ may be agent-written, so a link there is never followed."""
    data = files.read_beneath(copy, "local.properties", 1 << 20)
    text = data.decode("latin-1") if data is not None else ""
    kept = "".join(line for k, _, group in _properties(text) for line in group if k != "sdk.dir")
    if kept and not kept.endswith("\n"):
        kept += "\n"
    out = (kept + f"sdk.dir={_escape(str(sdk))}\n").encode("latin-1", "backslashreplace")
    files.replace_beneath(copy, "local.properties", out, 0o644)


def _daemon_jvm(copy: Path) -> None:
    """build-copy/gradle/gradle-daemon-jvm.properties keeps only the Java version: a vendor it names (JetBrains) or
    its download addresses would have Gradle refuse the JDKs harmonify found or fetch one itself. Rewritten before
    every build, as local.properties is (never through a link)."""
    data = files.read_beneath(copy, needs_mod.DAEMON_JVM, 1 << 20)
    if data is None:
        return
    kept = [(k, v) for k, v, _ in _properties(data.decode("latin-1")) if k == "toolchainVersion"]
    files.replace_beneath(copy, needs_mod.DAEMON_JVM,
                          "".join(f"{k}={_escape(v)}\n" for k, v in kept).encode("latin-1", "backslashreplace"), 0o644)



def _process(m: Migration, run: object, argv: list[str], logs: Path, started: float,
             mask: masking.Mask, agent: IO[str] | None = None, *, judged: Callable[[str], Result] | None = None,
             errors: re.Pattern[str] = ERRORS, label: str = "", policy: box.Policy,
             back: Callable[[str], str] = str, left_out: Callable[[str], bool] | None = None,
             seen: Callable[[str], None] | None = None, view: Callable[[Path], Path] | None = None,
             boxed: bool = True) -> Result:
    """_boxed with build-copy/.git naming the Git history while it runs (git_history.history_linked): every build of
    build-copy/ (Gradle's, Xcode's, the build-fix agent's asked through harmonify-build) starts here. `view`: the
    box's view of paths (box.seen), where it moves them."""
    with git_history.history_linked(m, view):
        return _boxed(m, run, argv, logs, started, mask, agent, judged=judged, errors=errors, label=label,
                      policy=policy, back=back, left_out=left_out, seen=seen, boxed=boxed)


def _boxed(m: Migration, run: object, argv: list[str], logs: Path, started: float,
           mask: masking.Mask, agent: IO[str] | None = None, *, judged: Callable[[str], Result] | None = None,
           errors: re.Pattern[str] = ERRORS, label: str = "", policy: box.Policy,
           back: Callable[[str], str] = str, left_out: Callable[[str], bool] | None = None,
           seen: Callable[[str], None] | None = None, boxed: bool = True) -> Result:
    """One build of build-copy/ in the run's `build` unit, Gradle's and Xcode's alike. In harmonify's build box
    (`policy`), or (`boxed` False) outside it with the policy's environment and folder only, for the project as the
    customer gave it; a copy that must be boxed (_must_box) never starts outside the box, whatever the caller says.
    Output masked into `logs`, the disk watched, stopped after MINUTES; a failure read by `judged` (default judge),
    its error lines by `errors`. `label`: the log's name for another platform's build; the rest as in _reader."""
    keep: collections.deque[str] = collections.deque(maxlen=KEEP_LINES)
    shown: collections.deque[str] = collections.deque(maxlen=KEEP_LINES)
    LOG.info(f"{label or 'Android build: ' + ' '.join(argv[-1:])}, log {logs.name}"
             + ("" if boxed else ", outside the box (the project as the customer gave it)"))
    # opened before the build starts, so a log that can't be opened fails the build here instead of leaving its output
    # undrained; never through a link, and under a run through the pinned harmonify-data/
    log = open(logs, "a", encoding="utf-8", errors="replace",
               opener=lambda p, fl: files.open_in(logs.parent, logs.name, fl))
    start = functools.partial(run.start, "build")  # type: ignore[attr-defined]
    pipes = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    try:
        if not boxed and _must_box(m):
            raise RuntimeError("a build of code the build-fix agent may have written starts only in the box")
        p = box.popen(policy, argv, start=start, **pipes) if boxed else start(argv, env=policy.env, cwd=policy.cwd, **pipes)
    except box.LinkedFolder as e:  # a link the agent put where the build writes: its to remove, as Linked's
        log.close()
        return Result(False, "failed", summary=str(e), text=str(e), agent=str(e))
    except BaseException:
        log.close()
        raise
    said: list[str] = []
    reader = threading.Thread(target=_reader, args=(p.stdout, log, keep, mask, agent, shown, said, back, left_out, seen),
                              daemon=True, name="android-build")
    reader.start()
    end, last_check = time.monotonic() + MINUTES * 60, time.monotonic()
    try:
        while True:
            try:
                code = p.wait(1)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() - last_check >= DISK_EVERY:
                    last_check = time.monotonic()
                    if low := disk.low(_disks(m)):
                        raise DiskFull(*low[0])
                if time.monotonic() >= end:
                    code = -1
                    keep.append(f"harmonify: the build ran longer than {MINUTES} minutes and was stopped")
                    break
    finally:
        run.stop("build", grace=10)  # type: ignore[attr-defined]
        reader.join(10)
    lines = list(keep)
    text = "\n".join(lines)
    refused = denials.ended(p, policy, "build", said, failed=code != 0) if boxed else []  # into the run's records
    if code == 0:
        return Result(True, "ok", logs, text=text, agent=_summary(list(shown), errors) if agent is not None else "")
    if any(w in text for w in NO_SPACE) or (low := disk.low(_disks(m))):  # the OS's words, or the disk now
        found = disk.low(_disks(m))
        raise DiskFull(*(found[0] if found else (m.folder, 0)))
    # what harmonify's box refused it, beyond what every build is refused: the failure may be the box's
    # the agent's line (denials.blocked) first, then what was refused
    named = mask.text(f"\n{refused[0]}\n{denials.NAMED}{'; '.join(refused[1:11])}") if refused else ""
    return replace((judged or judge)(text), log=logs, summary=_summary(lines, errors) + named, text=text,
                   agent=_summary(list(shown), errors) + named if agent is not None else "")


def judge(text: str, ro_cache: Path | None = None) -> Result:
    """What a failed build's output says, in this order after the caller's disk check: missing parts, a refused
    login (401/403 naming its host), a task that isn't there; the network is the probe's to decide (step3)."""
    parts = needs_mod.from_failure(text)
    if parts or needs_mod.java_from_failure(text) or needs_mod.toolchains_from_failure(text):
        return Result(False, "parts", parts=tuple(parts))
    if m := ACCESS.search(text):
        return Result(False, "access", host=repos._host(m[1]), code=m[2])
    if sys.platform == "darwin" and "Bad CPU type" in text and (m := BAD_CPU.search(text)):
        return Result(False, "intel", tool=Path(m[1] or m[2] or "?").name)
    if NO_TASK.search(text):
        return Result(False, "no-task")
    return Result(False, "failed")


def connect_hosts(text: str) -> list[str]:
    """The hosts the output's connection failures name (the words only name hosts; the probe decides)."""
    found: list[str] = []
    for line in text.splitlines():
        if CONNECT.search(line):
            found += [h for h in URL_HOST.findall(line) if h not in found]
            if m := re.search(r"(?:UnknownHostException|Could not resolve host):?\s*([A-Za-z0-9.-]+\.[A-Za-z]{2,})",
                              line):
                found.append(m[1]) if m[1] not in found else None
    return found


def pending(m: Migration, record: dict[str, object]) -> bool:
    """Step 3 runs at this run's start: a project copy to build from, no original app saved (an APK, or an iOS
    app's .app folder) and no build ending recorded (built or source-only)."""
    ab = record.get("android_build")
    if isinstance(ab, dict) and ab.get("outcome") in ("built", "source-only"):
        return False
    if record.get("source_platform") == "ios":  # built with Xcode (harmonify.ios.build)
        return m.original.is_dir() and not (m.records / ORIGINAL_APP).is_dir()
    return m.original.is_dir() and not (m.records / ORIGINAL_APK).is_file()


def fallback_why(record: dict[str, object]) -> str:
    """The why of a source-only build ending ("" otherwise)."""
    ab = record.get("android_build")
    return str(ab.get("why") or "") if isinstance(ab, dict) and ab.get("outcome") == "source-only" else ""


def recorded_parts(record: dict[str, object]) -> tuple[str, ...]:
    """The parts a build that fell back for a licence or a refused download needed, or a reopened one carries over
    (asked again at step 6b)."""
    ab = carried(record)
    if ab is None:
        return ()
    return tuple(p for p in ab.get("parts") or () if isinstance(p, str))  # type: ignore[union-attr]


def early_downloads(root: Path, majors: tuple[int, ...] = ()) -> list[toolchain.Tool]:
    """What step 6b's size question covers besides the SDK parts (with auto_download off): the Gradle distribution
    `root`'s (original/'s) wrapper names when harmonify doesn't hold it yet, and Temurin for each Java major its files
    name (and `majors`, recorded by a fallback) that no JDK here has. Step 3 then downloads them without asking
    again. ConfigError or ValueError when that can't be worked out (step 3 says why)."""
    n = needs_mod.read(root)
    if not n.gradle_url:  # no wrapper: step 3 falls back without building, nothing to download
        return []
    out = []
    if not toolchain.complete(gradle.folder(n.gradle_url, n.gradle_sha256)):  # as gradle.distribution keys it
        what = t("tool.gradle", version=gradle.version(n.gradle_url))
        out.append(gradle.tool(n.gradle_url, n.gradle_sha256, toolchain.size_of(n.gradle_url, what)))
    found = {j.major for j in java.find() if java.usable(j)}  # one the build's box can't read: harmonify's own instead
    return out + [temurin.latest(major) for major in sorted({n.java, *n.toolchains, *majors} - found)]


def carried(record: dict[str, object]) -> dict[str, object] | None:
    """The build record whose parts and Java majors are asked again at step 6b and installed first by step 3: a
    licence or refused-download fallback, a reopen, or a step 3 that stopped after clearing its reopen."""
    ab = record.get("android_build")
    if not isinstance(ab, dict):
        return None
    return ab if fallback_why(record) in ("licence", "parts") or ab.get("reopen") or ab.get("outcome") == "" else None


def recorded_majors(record: dict[str, object]) -> tuple[int, ...]:
    """The Java majors a refused-download fallback recorded (or a reopen carries over)."""
    ab = carried(record)
    return tuple(j for j in (ab or {}).get("majors") or () if type(j) is int)  # type: ignore[union-attr]


def _apk_text(reason: dict[str, object], lang: str) -> str:
    """Why a build's APK can't be used (_no_apk, _built), in `lang`: recorded as its key and values, so the report and
    a later run say it in their own language."""
    from harmonify.migration.hap_install import MAX_APK, size_text

    def say(key: str, **params: object) -> str:
        return messages.render(lang, f"android.apk.{key}", **params)

    key = str(reason.get("key"))
    if key == "over":
        names = "; ".join(say("big", name=n, size=size_text(b)) for n, b in reason["big"])  # type: ignore[attr-defined]
        return say(key, names=names, limit=size_text(MAX_APK, down=True))
    params = {k: v for k, v in reason.items() if k != "key"}
    return say(key, **params | ({"name": say("agents")} if "name" in params and not params["name"] else {}))


def why_text(why: str, params: dict[str, object], lang: str | None = None, ios: bool = False) -> str:
    """A fallback's reason in `lang` (the user's by default); a part Google doesn't offer, or why an APK can't be used,
    is said in it. `ios`: an iOS app's build, in its own words where the reason names the platform (`_ios` keys)."""
    lang = lang or messages.language()
    if why in ("not_offered", "entry_refused"):
        params = {**params, "text": android_sdk.parts_text(list(params.get("parts") or ()), lang)}  # type: ignore[call-overload]
    elif why == "no_apk" and isinstance(params.get("apk"), dict):
        params = {**params, "text": _apk_text(params["apk"], lang)}  # type: ignore[arg-type]
    elif why == "cannot" and isinstance(params.get("text"), str):  # the AI's own sentence: the texts holding it end it
        params = {**params, "text": params["text"].rstrip(" .。!！?？") or params["text"]}
    key = f"fallback.why.{why}"
    return messages.render(lang, f"{key}_ios" if ios and messages.has(f"{key}_ios") else key, **params)


@dataclass
class _Step:
    m: Migration
    state: object
    backend: object
    run: object
    record: dict[str, object]
    creds: repos.Creds = field(default_factory=lambda: repos.Creds({}, {}))
    parts: set[str] = field(default_factory=set)
    toolchains: set[int] = field(default_factory=set)
    java: int | None = None
    tried: set[str] = field(default_factory=set)
    rounds: int = 0
    orig: needs_mod.Needs | None = None  # what original/'s files name: what step 6b's size question covered
    recorded: set[str] = field(default_factory=set)  # parts a fallback recorded, asked again at step 6b
    recorded_majors: set[int] = field(default_factory=set)  # Java majors likewise
    relay: object = None  # the run's relay: the build-fix agent's requests
    fixer: object = None  # the build-fix agent, once it started

    def ask(self, question: Callable, timed: bool = True) -> object:
        from harmonify.migration import phones

        return phones.ask_under(self.m, self.state, question, timed)  # type: ignore[arg-type]

    def late(self, question: str) -> bool:
        """A download step 6b's size question didn't cover (found from a build failure), with auto_download off:
        asked under the screen, timed; no answer is no."""
        return bool(self.ask(lambda hook: terminal.confirm(question, default=False, esc_cancels=False,
                                                           timeout=config.question_timeout(), hook=hook)))


def _platform(record: dict[str, object]) -> str:
    """The source app's platform as harmonify's log names its build (an iOS app's is Xcode's)."""
    return "iOS" if record.get("source_platform") == "ios" else "Android"


def _record(m: Migration, **fields: object) -> dict[str, object]:
    rec = layout.open(m.folder)[1]
    old = rec.get("android_build") if isinstance(rec.get("android_build"), dict) else {}
    new = {k: v for k, v in {**old, **fields}.items() if v is not None}  # type: ignore[dict-item]
    layout.write_record(m, rec := rec | {"android_build": new})
    return rec


class AskFirst(Exception):
    """A download step 6b's size question didn't cover, met by the build-fix agent's build: never asked from there;
    the round halts and step 3 asks it."""


def _tools(s: _Step, n: needs_mod.Needs, agent: bool = False) -> Tools:
    """Java, the SDK parts and Gradle for this build: the first JDK of the needed major, else Temurin; the user's SDK
    when it has every part, else harmonify's own; harmonify's own distribution. Downloads go to the log: the live
    screen owns the terminal. What step 6b's size question covered downloads without asking; with auto_download off
    the rest is asked under the screen (toolchain.Declined on a no), or for the build-fix agent's build (`agent`)
    raises AskFirst. LicenceNeeded for a part whose licence isn't accepted."""
    major = s.java or n.java
    source = _source(s.m, n)  # first: a refused one installs nothing
    orig = s.orig or n
    early, covered = {orig.java, *orig.toolchains, *s.recorded_majors}, set(orig.packages) | s.recorded
    screen = sys.stdout  # the question goes to the screen, not to the log the downloads' lines go to

    def late(question: str) -> bool:
        if agent:
            raise AskFirst(question)
        with contextlib.redirect_stdout(screen):
            return s.late(question)

    with contextlib.redirect_stdout(_Lines()):
        packages = set(n.packages) | s.parts
        sdk, todo = android_sdk.build_sdk(packages)  # first: a part Google doesn't offer downloads no Java either
        android_sdk.install(todo, ask=(lambda q: True) if set(todo) <= covered else late, out=_Lines())
        # covered by 6b only when it is original/'s; one the agent named is asked like any other late download
        for want in sorted({major, *n.toolchains, *s.toolchains}):
            found = [j for j in java.find() if j.major == want]
            if not any(java.usable(j) for j in found):
                if found:  # one the box can't read
                    (s.state.say if s.state is not None else print)(  # type: ignore[attr-defined]
                        t("java.box_own", path=found[0].home, major=want))
                toolchain.install(temurin.latest(want), ask=late, asked=want in early)
        jdks = java.find()
        same = [j for j in jdks if j.major == major]
        jdk = next((j for j in same if java.usable(j)), same[0])  # one the box can read first (Windows)
        dist = gradle.distribution(*source, ask=late, asked=source == (orig.gradle_url, orig.gradle_sha256),
                                   say=s.state.say if s.state is not None else print)  # type: ignore[attr-defined]
    # Gradle's toolchains: the ones the box can read; an administrator's elsewhere would stop the box (Windows)
    homes = tuple(dict.fromkeys(j.home for j in jdks if j.version and (j is jdk or java.usable(j))))
    own = sdk == android_sdk.own_sdk()
    wanted = {major, *n.toolchains, *s.toolchains}
    _use(s.m, [*(j.home for j in jdks if j.major in wanted), *(sdk.joinpath(*p.split(";")) for p in packages if own)])
    return Tools(dist, jdk.home, homes, sdk, "harmonify" if own else "yours", major)


def _use(m: Migration, used: list[Path]) -> None:
    """The downloaded tools this build uses (harmonify's Java and Android SDK parts) join the migration's used-tools
    list (`run.tools`) and its index entry, so `cache clean` keeps them while the migration is unfinished, stopped
    or not. The next start's run settings reset the list; a pending build adds them again."""
    from harmonify.migration import index

    tdir = toolchain.tools_dir()
    rec = layout.open(m.folder)[1]
    run_ = rec.get("run") if isinstance(rec.get("run"), dict) else {}
    old = [p for p in run_.get("tools") or [] if isinstance(p, str)]  # type: ignore[union-attr]
    new = list(dict.fromkeys([*old, *(str(p) for p in used if p.is_relative_to(tdir))]))
    if new != old:
        layout.write_record(m, rec := rec | {"run": run_ | {"tools": new}})  # type: ignore[operator]
        index.add(m, rec)


def _copy_needs(m: Migration) -> needs_mod.Needs:
    """needs.read of build-copy/ (agent-written): the up-front scan first (project.scan, project.skipped left out),
    so a link or module folder out of the copy gets one answer whatever is out there (Linked)."""
    return needs_mod.read(m.build_copy, agent=True)


def _source(m: Migration, n: needs_mod.Needs) -> tuple[str, str | None]:
    """The Gradle distribution (address, checksum) to fetch. Once the build-fix agent may have written build-copy/'s
    wrapper, only the original project's own, or a services.gradle.org file checked against Gradle's published
    checksum (never the wrapper's); anything else raises gradle.Refused: harmonify fetches it into the Gradle home
    every migration shares."""
    url, sha = n.gradle_url or "", n.gradle_sha256
    if not _agent_wrote(m) or (url, sha) == needs_mod._wrapper(m.original):
        return url, sha
    if url.startswith(gradle.OFFICIAL):
        return url, None
    raise gradle.Refused(f"the Gradle distribution must be the project's original one or come from {gradle.OFFICIAL} "
                         "(harmonify checks it against Gradle's published checksum)")


def _licence(s: _Step, lics: list[android_sdk.Licence]) -> str | None:
    """A licence found only from a build failure, under the screen: its text in records/licence-<id>.txt,
    the timed question; no answer is no. The id refused, else None."""
    for lic in lics:
        text = s.m.records / f"licence-{lic.id}.txt"
        files.atomic_write(text, lic.text.encode(), mode=0o600, prefix=".licence-")
        where = t("android.licence.file", id=lic.id, file=terminal.short_path(text))
        yes = s.ask(lambda hook: terminal.confirm(t("licence.run_ask", id=lic.id), default=False, warn=[where],
                                                  no=t("start.build_fix_no"), esc_cancels=False,
                                                  timeout=config.question_timeout(), hook=hook))
        if not yes:
            return lic.id
        android_sdk.accept(lic)
    return None


def _access(s: _Step, host: str, code: str) -> str | None:
    """A login refused by `host`: the timed question for each name its repository reads; the fallback's why when no
    answer came or harmonify can't fill it."""
    repo = next((r for r in s.creds.repos if r.host == host or r.host.split(":")[0] == host.split(":")[0]), None)
    if repo is None or not repo.fillable:
        return "cant_fill"
    mid = str(s.record.get("id") or "")
    try:
        stored = secrets.get_repositories(mid)
    except Exception:  # an unreachable store: the answers still reach this run's builds
        stored = {}
    given: dict[str, str] = {}
    for _, name in repo.names:

        def question(hook: object, name: str = name) -> object:
            return terminal.secret(t("access.ask", name=name), timeout=config.question_timeout(), hook=hook,
                                   title=t("access.intro", host=host, code=code), none=t("access.none"))

        if value := (s.ask(question) or ""):
            given[name] = str(value)
    if not given:
        return "access"
    with contextlib.suppress(Exception):
        secrets.put_repositories(mid, stored | given)
    for k, v in given.items():
        masking.active().add("secret.what.project", v, "store", entry=k, file=repo.file)
    props = {**s.creds.props, **{k: v for k, v in given.items() if ("property", k) in repo.names}}
    env = {**s.creds.env, **{k: v for k, v in given.items() if ("env", k) in repo.names}}
    s.creds = replace(s.creds, props=props, env=env)
    return None


def _offered(part: str) -> bool:
    """Whether Google's index offers `part` here; an index that can't be read counts as offering it (its download
    then fails or waits for the network as any other)."""
    try:
        return android_sdk.offered([part]) is not None
    except (config.ConfigError, ValueError):
        return True


def _network(s: _Step, text: str, also: Iterable[str] = ()) -> str | None:
    """After a failed build, the network probe decides: the AI's host and the hosts the output's connection
    failures name (else `also`, the caller's own reading; else the two public repositories). All unreachable:
    "network" (the caller waits); one unreachable while the AI's host answers: that host; else None."""
    backend = s.backend
    url = backend.api_url(backend.login_kind(s.m)) if backend is not None else network.DEFAULT  # type: ignore[attr-defined]
    named = connect_hosts(text) or list(also)
    hosts = named or list(DEFAULT_HOSTS)
    ai = network.reachable(url)
    down = [h for h in hosts if not network.reachable(f"https://{h}")]
    if not ai and len(down) == len(hosts):
        return "network"
    if ai and named and down:
        return down[0]
    return None


def _fallback(s: _Step, why: str, result: Result | None = None, **params: object) -> None:
    """The source-only fallback: recorded with why (and the host, licence and parts), said once on the screen with
    the bell, and in the report with Gradle's error. For a reason in ASK, on a screen someone can answer, the user
    chooses first."""
    if why in ASK and s.state is not None and terminal.is_interactive():
        _ask_unbuilt(s, why, result, params)
    _record(s.m, outcome="source-only", why=why, host=params.get("host") or None,
            licence=params.get("id") or None, parts=list(params.get("parts") or ()) or None,
            majors=list(params.get("majors") or ()) or None,
            error=(result.summary[:2000] if result is not None and result.summary else None), reopen=None,
            text=params.get("text") or None, apk=params.get("apk") or None, tool=params.get("tool") or None)
    ios = s.record.get("source_platform") == "ios"
    text = t("fallback.notice_ios" if ios else "fallback.notice", why=why_text(why, params, ios=ios))
    LOG.warning(f"the {_platform(s.record)} app wasn't built ({why}); the migration compares with the source code "
                "only")
    state = s.state
    if state is not None:
        state.drop_build()  # type: ignore[attr-defined]
        state.say(text)  # type: ignore[attr-defined]
        if why in REOPEN:
            from harmonify.cli import migrations

            key = REOPEN[why]
            state.say(t(key, name=migrations.continue_command(s.m.folder).removeprefix(  # type: ignore[attr-defined]
                "harmonify migrate ")))
    attention.attention(state, "source-only", "notify.source_only", name=s.m.name,  # type: ignore[arg-type]
                        why=why_text(why, params, ios=ios))


def _ask_unbuilt(s: _Step, why: str, result: Result | None, params: dict[str, object]) -> None:
    """The original app still can't be built: the run waits, with no timeout, until the user picks. Stop (as Ctrl+C):
    nothing is recorded, so the continue builds its saved copy again once they fixed what it needs. Or go on with the
    source code only: returns, and the fallback is recorded."""
    from harmonify.migration.agent_loop import Stopped  # not at import: the loop imports this module

    def stop() -> None:
        raise Stopped("stopped")

    # the build's own error: its first lines past Gradle's frame ("FAILURE: …", "* What went wrong:", "> " marks)
    error = [x for line in (result.summary if result is not None else "").splitlines()
             if (x := line.strip().lstrip("> ").strip()) and not x.startswith(("FAILURE:", "* ", "** "))]
    pause.wait(s.m, "original-unbuilt", {"why": why, "text": str(params.get("text") or ""),
                                         "error": messages.shortened("; ".join(error[:3]), 300),
                                         "ios": s.record.get("source_platform") == "ios"},
               lambda: False, itertools.repeat(3600), s.state,  # type: ignore[arg-type]
               [pause.Offer("pause.offer_stop", stop), pause.Offer("pause.offer_source_only", lambda: None)],
               answer=True)


def step3(m: Migration, run: object, state: object, backend: object = None, relay: object = None,
          loop: Callable[[_Step, str, str], None] | None = None, word: str = "") -> tuple[str, str] | None:
    """Step 3 at a run's start, before the original app is installed: the build copy, the tools, the build and its
    judgement, then the build-fix agent when fix_original_build allows it (`relay`: the run's, which carries its
    requests), until an APK (records/original-app.apk, installed by step 4) or the source-only fallback. None when the
    run goes on; (reason, text) when it stops: `disk-full`, or an account ending, a crash loop or Codex failing its
    checks in a build-fix round. `loop` and `word`: another platform's builds (harmonify.ios.build) in this frame."""
    from harmonify.migration import build_fix

    record = layout.open(m.folder)[1]
    ab = record.get("android_build") if isinstance(record.get("android_build"), dict) else {}
    s = _Step(m, state, backend, run, record, relay=relay)
    if state is not None:
        state.add_build()  # type: ignore[attr-defined]
        state.begin("android_build")  # type: ignore[attr-defined]
        first = not any(r.get("type") == "android-build" for r in records.read(m))
        state.activity.set(word or ("android_build_first" if first else "android_build"))  # type: ignore[attr-defined]
    try:
        try:
            free = scaffold._tree(m.original)[0]
            if low := disk.low([m.folder], need=disk.NEED + free):
                raise DiskFull(*low[0])
            scaffold.build_copy(m, fresh=bool(ab.get("reopen")))  # type: ignore[union-attr]
            files.pin(m.build_copy)  # before the agent can act: every later open of it checked (files.Replaced)
            if ab.get("reopen"):  # type: ignore[union-attr]
                _record(m, reopen=None, agent_wrote=False, outcome="", changes=None)
            if loop is not None:
                return loop(s, str(record.get("module")), str(record.get("variant")))
            stored = {}
            with contextlib.suppress(Exception):  # an unreachable store: built without the stored answers
                stored = secrets.get_repositories(str(record.get("id") or ""))
            s.creds = repos.creds(m.original, stored)
            s.recorded = set(recorded_parts(record))  # as this step found it, before the reopen was cleared
            s.parts |= s.recorded
            s.recorded_majors = set(recorded_majors(record))
            s.toolchains |= s.recorded_majors  # installed before the first build, as the recorded parts
            _loop(s, str(record.get("module") or ":app"), str(record.get("variant") or "debug"))
        except files.Replaced:
            files.check(m.data)  # harmonify-data/ itself replaced: the run stops, never a fallback
            LOG.warning("build-copy/ was replaced while the build-fix agent worked: nothing more is read from it")
            _fallback(s, "replaced")
        except DiskFull as e:
            if state is not None:
                state.disk = {"path": str(e.path), "free": e.free}  # type: ignore[attr-defined]
            LOG.warning(f"the disk of {e.path} is almost full: the run stops; the continue resumes the "
                        f"{_platform(record)} build")
            return "disk-full", ""
        except build_fix.Stop as e:
            LOG.warning(f"the build-fix agent's round stops the run ({e.reason}); the continue resumes step 3")
            return e.reason, e.text
    finally:
        if s.fixer is not None:
            s.fixer.close()  # type: ignore[attr-defined]
        try:  # the agent's good APK (the project's withheld values compiled in): only this step 3 reads it, and
            files.remove_tree(m.data, "android-build")  # a killed run's is gone at the next step 3
        except (OSError, files.Replaced) as e:  # a replaced harmonify-data/: nothing deleted, the next write stops
            LOG.warning(f"android-build/ wasn't removed: {e!r}")
        _changes(s)
        files.unpin(m.build_copy)
        if state is not None:
            state.end("android_build") if "android_build" in state.steps else None  # type: ignore[attr-defined]
    return None


def _changes(s: _Step) -> None:
    """At the end of step 3, whatever the outcome: the AI's changes listed (records/build-fix-changes.diff and the
    record's `changes`), and said with the built notice. Never fails the step."""
    from harmonify.migration import build_fix

    try:
        record = layout.open(s.m.folder)[1]
        ab = record.get("android_build")
        if not isinstance(ab, dict) or not ab.get("agent_wrote"):
            return
        ios = "_ios" if record.get("source_platform") == "ios" else ""
        changed = build_fix.write_changes(s.m)
        ab = _record(s.m, changes=changed[:200] or None)["android_build"]
    except Exception as e:
        LOG.warning(f"listing the build-fix agent's changes failed: {e!r}")
        return
    if ab.get("outcome") == "built" and changed and s.state is not None:  # type: ignore[union-attr]
        s.state.say(t(f"build_fix.built_one{ios}") if len(changed) == 1  # type: ignore[attr-defined]
                    else t(f"build_fix.built{ios}", n=len(changed)))


def _agent_wrote(m: Migration) -> bool:
    """The build-fix agent may have written build-copy/ (recorded before its first round)."""
    return bool((layout.open(m.folder)[1].get("android_build") or {}).get("agent_wrote"))  # type: ignore[union-attr]


def _must_box(m: Migration) -> bool:
    """A build of build-copy/ starts only in harmonify's box once the build-fix agent may have written the copy, or
    when harmonify's tools are somewhere an AI command may write (writable_by_ai): such a command could have replaced
    the Gradle an unboxed build would run."""
    return _agent_wrote(m) or writable_by_ai(m, toolchain.tools_dir())


def writable_by_ai(m: Migration, p: str | os.PathLike[str]) -> bool:
    """`p` (a program harmonify would run outside its box) is somewhere an AI command may write, by its name or where
    it leads: a temp folder, or inside a migration (a round's folder, its mailbox)."""
    return files.in_temp(Path(p)) or files.within(p, (m.folder, *box._known()))


def _fix_refused(s: _Step) -> str | None:
    """None when the build-fix agent may work; else the fallback's why: the `fix_original_build` setting says no, or
    the migration's own answer did (from a harmonify that still asked the question; its yes never
    outweighs the setting's no), or no relay carries its requests."""
    if s.relay is None:
        return "failed"
    answers = s.record.get("answers")
    state = answers.get("build_fix") if isinstance(answers, dict) else None
    return None if state != "refused" and config.get("fix_original_build")[0] == "yes" else "no_permission"


def _loop(s: _Step, module: str, variant: str) -> None:
    m = s.m
    ro, task, listed = True, None, False
    # which Gradle runs and the Java that runs it: original/'s wrapper, never the copy's, until the build-fix agent
    # may have written the copy; then the copy's only as _source admits it
    s.orig = orig = needs_mod.read(m.original)
    hosts = repos.hosts(m.original)
    carried: object = None  # what the build-fix agent's build met: judged here as harmonify's own build's
    while True:
        probe = True  # after a failure only the build-fix agent can change, no network probe
        if isinstance(carried, android_sdk.LicenceNeeded):
            lics, carried = carried.lics, None
            if refused := _licence(s, lics):
                return _fallback(s, "licence", id=refused, parts=sorted(s.parts))
            continue
        if isinstance(carried, Result):
            r, carried = carried, None
        else:  # nothing carried, or a download the agent's build met (AskFirst): asked here, then built
            carried = None
            if low := disk.low(_disks(m)):  # before the downloads: a full disk is the resumable stop
                raise DiskFull(*low[0])
            try:
                n = _copy_needs(m)
                if not _agent_wrote(m):
                    n = replace(n, gradle_url=orig.gradle_url, gradle_sha256=orig.gradle_sha256, java=orig.java)
                if not n.gradle_url:
                    return _fallback(s, "no_wrapper")
                tools = _tools(s, n)
            except android_sdk.LicenceNeeded as e:
                if refused := _licence(s, e.lics):
                    return _fallback(s, "licence", id=refused, parts=sorted(s.parts | set(n.packages)))
                continue
            except (gradle.Refused, Linked) as e:  # the agent's wrapper or link: the agent's to fix next round
                r = Result(False, "failed", summary=str(e), text=str(e), agent=str(e))
                if isinstance(e, Linked) and not _agent_wrote(m):  # the project's own link: no agent made it
                    return _fallback(s, "failed", r)
            except android_sdk.NotOffered as e:  # no download failed: no network probe; the agent's when it named it
                LOG.info(f"{e} ({e.params.get('why')})")
                if not _agent_wrote(m):
                    return _fallback(s, (e.key or "").removeprefix("android."), parts=[e.params["path"]])
                r, probe = Result(False, "failed", summary=str(e), text=str(e), agent=str(e)), False
            except toolchain.Declined:  # a download found from a failure, refused under the screen
                # what only the agent's copy names is recorded too, so the continue's step 6b names it
                agent = _agent_wrote(m)
                return _fallback(s, "parts", parts=sorted(s.parts | (set(n.packages) if agent else set())),
                                 majors=sorted(s.toolchains | ({s.java} if s.java else set())
                                               | ({n.java, *n.toolchains} if agent else set())))
            except (config.ConfigError, ValueError, StopIteration) as e:
                if isinstance(e, config.ConfigError) and e.key == "download.space":  # resumable, never a fallback
                    folder = Path(str(e.params.get("folder") or m.folder))
                    raise DiskFull(folder, shutil.disk_usage(folder).free if folder.is_dir() else 0) from None
                no_mac = isinstance(e, config.ConfigError) and e.key == "java.no_macos"  # the network can't change it
                if no_mac and not _agent_wrote(m):
                    return _fallback(s, "no_java_macos", text=str(e.params["major"]))  # the record keeps it as text
                if no_mac:  # the Java the agent's changes need: its next round's, as NotOffered
                    r, probe = Result(False, "failed", summary=str(e), text=str(e), agent=str(e)), False
                elif _network(s, "") == "network":
                    _wait(s)
                    continue
                else:
                    return _fallback(s, "failed", Result(False, "failed", summary=str(e)))
            else:
                t0 = time.monotonic()
                r = run(m, s.run, (module, variant), s.creds, masking.active(), tools=tools, ro_cache=ro, task=task)
                n_build = 1 + sum(x.get("type") == "android-build" for x in records.read(m))
                records.append(m, "android-build", n=n_build, ok=r.ok, kind=r.kind,
                               minutes=round((time.monotonic() - t0) / 60, 1), host=r.host)
                if r.ok:
                    return _built(s, r, tools, module, variant, task)
                if r.kind == "parts" and _more_parts(s, r, tools):
                    continue
        if r.kind == "access":
            why = _access(s, r.host, r.code)
            if why is None:
                continue
            return _fallback(s, why, r, host=r.host)
        if r.kind == "intel":  # no Rosetta: the source-only path, with the program named
            return _fallback(s, "intel_macos", r, tool=r.tool)
        # the read-only cache mid-change: once without it
        if ro and (cache := _ro_cache(_must_box(m))) and str(cache) in r.text:
            ro = False
            continue
        net = _network(s, r.text) if probe else None
        if net == "network":
            _wait(s)
            continue
        # a host only the agent's changes name is the agent's to fix, never the project's fallback
        if net and (s.fixer is None or net.split(":")[0] in {h.split(":")[0] for h in hosts}):
            return _fallback(s, "unreachable", r, host=net)
        if r.kind == "no-task" and not listed:
            listed = True
            task = _pick_task(s, module, variant, tools)
            if task:
                continue
        if (why := _fix_refused(s)) is not None:
            return _fallback(s, why, r)
        out = _fix(s, module, variant)
        if out.stop is not None:
            carried = out.stop
            continue
        if out.apk is not None:
            try:
                tools = _tools(s, _copy_needs(m))
            except (gradle.Refused, Linked) as e:  # changed since its good build: the next round's
                carried = Result(False, "failed", summary=str(e), text=str(e), agent=str(e))
                continue
            return _built(s, r, tools, module, variant, task, apk=out.apk)
        if out.why:
            return _fallback(s, out.why, r, text=out.text)


def _more_parts(s: _Step, r: Result, tools: Tools) -> bool:
    """Parts, a Java or toolchains a failure names that weren't tried yet: taken for the next build (≤ ROUNDS). A
    part Google doesn't offer is never taken: the failure stays the build-fix agent's, which can choose another."""
    new = [p for p in r.parts if p not in s.tried and _offered(p)]
    want = needs_mod.java_from_failure(r.text)
    # each says "at least": never an older Java than this one; and none Adoptium never published (javac's 14), which
    # leaves the failure a plain one, the build-fix agent's
    want = want if want and want > tools.java and _published(want) else None
    chains = {c for c in needs_mod.toolchains_from_failure(r.text) - s.toolchains if _published(c)}
    if not (new or want or chains) or s.rounds >= ROUNDS:
        return False
    s.rounds += 1
    s.tried |= set(new)
    s.parts |= set(new)
    s.toolchains |= chains
    s.java = want or s.java
    return True


def _published(major: int) -> bool:
    """A Java a failure named can be had: found here, or Adoptium has a build. A lookup that fails otherwise (no
    answer, a blocked address) counts as yes: the download then fails or waits for the network as any other."""
    if any(j.major == major and java.usable(j) for j in java.find()):
        return True
    try:
        temurin.latest(major)
    except temurin.NoRelease:
        return False
    except (config.ConfigError, ValueError):
        pass
    return True


def _fix(s: _Step, module: str, variant: str, agent: Callable[[object], tuple[bool, str]] | None = None,
         **kw: str) -> object:
    """The build-fix agent's next round; its Fixer lives for this step 3. `agent`: its builds (Gradle's by
    default), `kw` the Fixer's goal and word."""
    from harmonify.migration import build_fix

    if s.fixer is None:
        s.fixer = build_fix.Fixer(s.m, s.run, s.state, s.backend, s.relay,
                                  agent or (lambda svc: _agent_build_pinned(s, module, variant, svc)), **kw)
        s.fixer.open()  # type: ignore[attr-defined]
    return s.fixer.round()  # type: ignore[attr-defined]


NETWORK_STOP = "BUILD FAILED: the network is down; harmonify waits for it. Stop now."
DISK_STOP = "BUILD FAILED: the disk is almost full; harmonify stops the run. Stop now."


REPLACED_STOP = "BUILD FAILED: the project folder harmonify builds from was replaced; harmonify ends the round. Stop now."


def _agent_build_pinned(s: _Step, module: str, variant: str, svc: object) -> tuple[bool, str]:
    """_agent_build; build-copy/ replaced (files.Replaced) halts the round, and step 3 falls back with that reason."""
    try:
        return _agent_build(s, module, variant, svc)
    except files.Replaced as e:
        return svc.halt(e, REPLACED_STOP)  # type: ignore[attr-defined]


def _agent_build(s: _Step, module: str, variant: str, svc: object) -> tuple[bool, str]:
    """The build-fix agent's `harmonify-build build`: harmonify's build of build-copy/ with the same settings, logins
    and disk watch; parts with accepted licences are installed and the build repeated here. What only the user can
    give (access, a licence) or a wait (the network, the disk) halts the round, and step 3 asks or waits: never a
    question from here. A success keeps the APK with the snapshot taken as the build started."""
    from harmonify.migration import build_fix

    m, ro, tail = s.m, True, "\nFull output: " + build_fix.OUTPUT
    halt = svc.halt  # type: ignore[attr-defined]
    snap = build_fix.snapshot(m.build_copy, s.fixer.skip)  # type: ignore[attr-defined]
    while True:
        try:
            n = _copy_needs(m)  # Linked, a ValueError: its text names the file only
            if not n.gradle_url:
                return False, "BUILD FAILED: gradle/wrapper/gradle-wrapper.properties names no Gradle distribution"
            tools = _tools(s, n, agent=True)
        except android_sdk.NotOffered as e:  # a part Google doesn't offer: the agent can choose another, no wait
            return False, f"BUILD FAILED: {e}"
        except android_sdk.LicenceNeeded as e:
            return halt(e, f"BUILD FAILED: the build needs Google's licence {e.lics[0].id}; harmonify is asking the "
                           "user. Stop now.")
        except AskFirst as e:
            return halt(e, "BUILD FAILED: the build needs a download harmonify is asking the user about. Stop now.")
        except (config.ConfigError, ValueError, StopIteration, toolchain.Declined) as e:
            if isinstance(e, config.ConfigError) and e.key == "download.space":  # as step 3's own build
                folder = Path(str(e.params.get("folder") or m.folder))
                return halt(DiskFull(folder, shutil.disk_usage(folder).free if folder.is_dir() else 0), DISK_STOP)
            no_mac = isinstance(e, config.ConfigError) and e.key == "java.no_macos"  # the agent can name another Java
            if not no_mac and _network(s, "") == "network":
                return halt(Result(False, "failed"), NETWORK_STOP)
            return False, f"BUILD FAILED: harmonify couldn't prepare the build: {e}"
        t0, w0 = time.monotonic(), time.time()
        try:
            r = run(m, s.run, (module, variant), s.creds, masking.active(), tools=tools, ro_cache=ro, agent_out=True)
        except DiskFull as e:
            return halt(e, DISK_STOP)
        n_build = 1 + sum(x.get("type") == "android-build" for x in records.read(m))
        records.append(m, "android-build", n=n_build, ok=r.ok, kind=r.kind,
                       minutes=round((time.monotonic() - t0) / 60, 1), host=r.host, agent=True)
        if r.ok:
            if (apk := _apk(m, module, w0, lambda: _abis(s), big := [])) is None:
                return False, "BUILD FAILED: " + why_text("no_apk", {"apk": _no_apk(big)}, "en")
            try:
                build_fix.keep_apk(m, apk, snap)
            except OSError as e:
                if e.errno not in files.NO_SPACE:
                    raise
                return False, "BUILD FAILED: " + why_text("no_apk", {"apk": {"key": "no_room", "name": apk.name}}, "en")
            return True, "BUILD OK" + tail
        if r.kind == "parts" and _more_parts(s, r, tools):
            continue
        if r.kind == "access":
            return halt(r, f"BUILD FAILED: {r.host} refused access ({r.code}); harmonify is asking the user. Stop now.")
        if r.kind == "intel":  # step 3 ends on the source-only path naming it (carried to _loop)
            return halt(r, f"BUILD FAILED: {r.tool} is built for Intel Macs only and this Mac can't run it. Stop now.")
        if ro and (cache := _ro_cache(True)) and str(cache) in r.text:  # the read-only cache mid-change
            ro = False
            continue
        if _network(s, r.text) == "network":
            return halt(r, NETWORK_STOP)
        return False, "BUILD FAILED\n" + r.agent + tail


def _wait(s: _Step) -> None:
    """The network is down: the network pause, until the AI's host answers again, then the build runs again."""
    backend = s.backend
    url = backend.api_url(backend.login_kind(s.m)) if backend is not None else network.DEFAULT  # type: ignore[attr-defined]
    from harmonify.migration import agent_loop

    pause.wait(s.m, "network", {}, lambda: network.reachable(url), agent_loop.NETWORK_GAPS, s.state)  # type: ignore[arg-type]


def _pick_task(s: _Step, module: str, variant: str, tools: Tools) -> str | None:
    """The variant's task isn't there: Gradle's task list once; its one debug assemble task, or the timed menu."""
    r = run(s.m, s.run, (module, variant), s.creds, masking.active(), tools=tools,
            task=f"{module.rstrip(':')}:tasks --all".replace("::", ":"))
    found = list(dict.fromkeys(re.findall(r"^(assemble\w*Debug)\b", r.text, re.M)))
    if not found:
        return None
    if len(found) == 1:
        return f"{module.rstrip(':')}:{found[0]}"
    i = s.ask(lambda hook: terminal.menu(t("variant.ask"), found, default=0, esc_cancels=False,
                                         timeout=config.question_timeout(), hook=hook))
    return f"{module.rstrip(':')}:{found[int(i or 0)]}"  # type: ignore[call-overload]


# AGP names an ABI split `<module>-<abi>-<variant>.apk`; alternatives longest first (armeabi-v7a before armeabi)
SPLIT = re.compile(r"-(universal|armeabi-v7a|arm64-v8a|x86_64|x86|armeabi|riscv64|mips64|mips)(?=[-.])")


def _abis(s: _Step) -> list[str]:
    """The ABIs of the run's Android device, preferred first: harmonify's emulator's image (booted or not: step 3 runs
    before it boots), a phone's own list; [] while no device is known (a source-only run)."""
    from harmonify.devices import emulator, phone_state
    from harmonify.devices.matching import Device

    if s.relay is not None and s.relay.source == "emulator":  # type: ignore[attr-defined]
        return [emulator.IMAGE.name, "arm64-v8a"]  # the x86_64 image runs arm64 code too: its abilist says so
    ok, serial = s.relay.source_device() if s.relay is not None else (False, "")  # type: ignore[attr-defined]
    return phone_state.abis(Device("android", serial, "device")) if ok else []


def _named(found: list[tuple[float, Path]]) -> dict[str, Path]:
    """The ABI splits among `found` by ABI ("universal" too), the newest of an ABI winning."""
    named: dict[str, Path] = {}
    for _, p in sorted(found, reverse=True):
        if x := SPLIT.search("-" + p.name):
            named.setdefault(x[1], p)
    return named


def _choose(found: list[tuple[float, Path]], abis: Callable[[], list[str]]) -> Path | None:
    """The APK to install of those the build wrote (an ABI split writes one per ABI): the only one; else a universal
    one; else the split of the device's first ABI that has one; else a 64-bit one (no device known, or none of its
    ABIs built: an x86_64 emulator runs arm64 code too, an arm64 one never x86 code); else the newest. `abis` is
    asked only for splits."""
    if len(found) > 1:
        named = _named(found)
        if "universal" in named:
            return named["universal"]
        if named and (pick := next((named[a] for a in (*abis(), "arm64-v8a", "x86_64") if a in named), None)):
            return pick
    return max(found)[1] if found else None


def _apk(m: Migration, module: str, since: float, abis: Callable[[], list[str]] = list,
         big: list[tuple[Path, int]] | None = None) -> Path | None:
    """The APK the build wrote under the module's output folder (_choose's pick for the device `abis` names). One over
    the copy limit (hap_install.MAX_APK) is left out and added to `big` with its size; then the device gets only what it
    can run, never an ABI it doesn't list. build-copy/ is agent-written: the module folder is resolved on a snapshot (a
    `projectDir = file('../x')` refused), and build/outputs/apk is walked by descriptor, each folder opened O_NOFOLLOW,
    so no link is followed and a link's target is never looked at."""
    try:
        snap = snapshot(m.build_copy)
        scan(snap)
        mods = dict(_modules(m.build_copy, snap))
    except (Linked, OSError):
        return None
    rel = snap.rel(mods.get(module, m.build_copy / module.strip(":").replace(":", "/")))
    at = snap.confine(rel) if rel is not None else None
    if at is None or at == MISSING or snap.kinds.get(at) != "dir":
        return None
    try:
        top = files._folder_beneath(m.build_copy, (*Path(at).parts, "build", "outputs", "apk"), False)
    except (OSError, ValueError):
        return None
    from harmonify.migration.hap_install import MAX_APK

    found: list[tuple[float, Path]] = []
    over: list[tuple[float, Path]] = []
    big = [] if big is None else big
    abis = functools.cache(abis)  # a phone's list is asked once

    def add(st: os.stat_result, p: Path) -> None:
        if st.st_mtime < since - 2:
            return
        if st.st_size > MAX_APK:
            big.append((p, st.st_size))
            over.append((st.st_mtime, p))
        else:
            found.append((st.st_mtime, p))

    def pick() -> Path | None:
        """_choose's pick of those under the limit; with a split over it, only what the device runs: a split it lists,
        else the newest APK named for no ABI (a build without splits: every ABI, as a universal one)."""
        named = _named(found)
        if not _named(over) or "universal" in named or not (listed := abis()):
            return _choose(found, abis)
        plain = [x for x in found if not SPLIT.search("-" + x[1].name)]
        return next((named[a] for a in listed if a in named), max(plain)[1] if plain else None)

    if isinstance(top, Path):  # Windows: walked by path, each step checked for links
        for d, dirs, names in os.walk(top):
            dirs[:] = [x for x in dirs if not files.is_link(Path(d) / x)]
            for p in (Path(d) / n for n in names if n.endswith(".apk")):
                if not files.is_link(p) and p.is_file():
                    add(p.stat(), p)
        return pick()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)

    def walk(here: int, path: Path, depth: int) -> None:
        for e in sorted(os.scandir(here), key=lambda e: e.name):
            with contextlib.suppress(OSError):
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth < 20:
                        sub = os.open(e.name, flags, dir_fd=here)
                        try:
                            walk(sub, path / e.name, depth + 1)
                        finally:
                            os.close(sub)
                elif e.name.endswith(".apk"):
                    st = os.stat(e.name, dir_fd=here, follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        add(st, path / e.name)

    try:
        walk(top, m.build_copy.joinpath(*Path(at).parts, "build", "outputs", "apk"), 0)
    except OSError:
        return None
    finally:
        os.close(top)
    return pick()


def _built(s: _Step, r: Result, tools: Tools, module: str, variant: str, task: str | None,
           apk: Path | None = None) -> None:
    """`apk`: the build-fix agent's last good APK (harmonify's own copy); else the build's own, copied first
    through files.open_beneath (build-copy/ is agent-written)."""
    from harmonify.android import apk as apk_file
    from harmonify.migration import agent_loop

    m = s.m
    temp = None
    name, reason = "", None  # "": the AI's last build's APK (android.apk.agents)
    if apk is None:
        started = (r.log.stat().st_mtime if r.log else time.time()) - MINUTES * 60
        found = _apk(m, module, started, lambda: _abis(s), big := [])
        name = found.name if found else ""
        if not found:
            reason = _no_apk(big)
        else:
            try:
                apk = temp = _private_apk(m, found)
            except (OSError, ValueError) as e:
                room = isinstance(e, OSError) and e.errno in files.NO_SPACE
                reason = {"key": "no_room" if room else "no_copy", "name": name}
    try:
        try:
            package = apk_file.package(apk) if apk else ""
        except ValueError:
            package = ""
        app_id = str(s.record.get("app_id") or "")
        if not apk or not package or (app_id and not package.startswith(app_id)):
            reason = reason or ({"key": "unreadable", "name": name} if not package else
                                {"key": "other_app", "name": name, "package": package, "app_id": app_id})
            LOG.warning(f"the build passed but gave no usable APK: {_apk_text(reason, 'en')}")
            return _fallback(s, "no_apk", apk=reason)
        agent_loop.save_apk(m, apk)  # before the outcome: a recorded success always has its APK
    finally:
        if temp is not None:
            files.unlink_beneath(m.data, temp.relative_to(m.data))
    built = (task.rpartition(":assemble")[2] if task else variant)
    built = built[:1].lower() + built[1:]
    version = gradle.folder_version(tools.dist)
    rec = _record(m, outcome="built", why="", sdk=tools.sdk_owner, java=tools.java, gradle=version or tools.dist.name,
                  variant=built, error=None, apk=None)
    layout.write_record(m, rec | {"source_apk_built": True})
    LOG.info(f"the Android app is built ({built}, {package}); installed on the source device next")
    if s.state is not None:
        s.state.built = built  # type: ignore[attr-defined]


def _no_apk(big: list[tuple[Path, int]]) -> dict[str, object]:
    """Why the build gave no APK to use (_apk_text): the ones over the copy limit, by name and size, or none found."""
    return {"key": "over", "big": [[p.name, n] for p, n in big]} if big else {"key": "none"}


def _private_apk(m: Migration, found: Path) -> Path:
    """`found` copied into harmonify-data/android-build/, read without following a link on the way. A copy that
    fails leaves nothing and raises."""
    from harmonify.migration.hap_install import MAX_APK, copy_regular

    folder = config.private_dir(m.data / "android-build", own=True)
    tmp = folder / f".built-{os.getpid()}.apk"
    try:
        copy_regular(found, tmp, m.build_copy, MAX_APK)
    except (OSError, ValueError):
        files.unlink_beneath(m.data, tmp.relative_to(m.data))
        raise
    return tmp
