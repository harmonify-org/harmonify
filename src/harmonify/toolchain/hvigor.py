"""The one HarmonyOS build (ohpm + hvigor): the agent's `hmfy build`, the final build and `install`'s build.
`python -I -m harmonify.toolchain.hvigor <app>` prints its Result as one JSON line."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from harmonify import config
from harmonify.agent.hmfy import guards
from harmonify.agent.hmfy.locks import lock
from harmonify.migration.app_identity import template_values_left
from harmonify.system import env as system_env
from harmonify.system import files
from harmonify.toolchain import baseline, huawei, paths
from harmonify.toolchain.baseline import PINNED, Baseline

OHPM_FAILED = "ohpm install failed:"  # errors[0] of a build whose library fetch failed
NO_RESULT = "the build gave no result:"  # errors[0] of a build entry that printed no Result (BUSY, a crash)
REFUSED = "BUILD REFUSED:"  # errors[0] of a build harmonify wouldn't start (ohpm hooks, no sandbox), errors[1] why
LEFT = 30  # s: a stopped build's last output; a process that left its tree may hold the pipe longer
# The only hosts a build's library fetch (ohpm install) may reach, through harmonify's proxy: ohpm's registry and the
# CDN its packages come from (measured enough for a real app with an ohpm dependency)
FETCH_HOSTS = ("ohpm.openharmony.cn", "contentcenter-drcn.dbankcdn.cn")
# the warm-up's own build of harmonify's template only: hvigor installs pnpm from npm into a fresh build home
WARM_HOSTS = (*FETCH_HOSTS, "registry.npmjs.org")  # the same with China servers on: harmonify knows no mirror of these
SKIP = frozenset({"oh_modules", "node_modules", "build", ".hvigor", ".harmonify", ".git"})  # not the project's own
# in the fetch box: ohpm's own config names the box's proxy (ohpm blanks HTTPS_PROXY for its .har downloads), then
# ohpm runs; the proxy is the box's, known only inside it
OHPM_SH = ('mkdir -p "$HOME/.ohpm" && printf \'https_proxy=%s\\nhttp_proxy=%s\\n\' "$HTTPS_PROXY" "$HTTP_PROXY" '
           '> "$HOME/.ohpm/.ohpmrc" && exec "$@"')  # POSIX: a shell starts in a few ms, Python in tens (the box's)
OHPM = ("import os,subprocess,sys;h=os.path.join(os.environ['USERPROFILE' if os.name=='nt' else 'HOME'],'.ohpm');"
        "os.makedirs(h,exist_ok=True);open(os.path.join(h,'.ohpmrc'),'w').write("
        "'https_proxy=%s\\nhttp_proxy=%s\\n'%(os.environ['HTTPS_PROXY'],os.environ['HTTP_PROXY']));"
        "sys.exit(subprocess.call(sys.argv[1:]))")


@dataclass
class Result:
    ok: bool
    hap: Path | None = None  # the newest unsigned HAP of a passing build
    errors: list[str] = field(default_factory=list)  # a failed build's error lines (or OHPM_FAILED and its output)
    api: list[str] = field(default_factory=list)  # why a compiled app can't run on its lowest API (guards)
    left: list[str] = field(default_factory=list)  # template values still in the app
    warnings: list[str] = field(default_factory=list)  # ArkTS warning lines
    min_api: int = guards.MIN_API  # the lowest API `api` was judged against
    # what harmonify's box refused a failed step (_named, also in errors) outside the folders it only reads: its own
    # rules, never a tool's own file that couldn't be opened or run
    named: str = ""


def build_lock() -> Path:
    """The build lock, alone in its folder: Codex's sandbox grants a folder, never a single file. A
    sandboxed agent can write that folder, so the lock is checked at every use (each round's profiles, each build):
    anything but a regular file of the user's with read and write for them (a chmod 000, a FIFO, a folder) would stop
    every later build, and is made again. The folder itself, still the user's, gets its mode 700 back first (the agent
    can chmod it)."""
    folder = config.config_dir() / "locks" / "build"
    if os.name != "nt":
        with contextlib.suppress(OSError):
            st = os.lstat(folder)
            if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != 0o700:
                os.chmod(folder, 0o700)
    path = config.private_dir(folder, own=True) / "harmonify-build.lock"
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return path
    if not stat.S_ISREG(st.st_mode) or (os.name != "nt" and (st.st_uid != os.getuid() or st.st_mode & 0o600 != 0o600)):
        files.remove_tree(path.parent, path.name)
        os.close(files.open_in(path.parent, path.name, os.O_RDWR | os.O_CREAT))
    return path


def _strict_cache(app: Path, scratch: Path) -> None:
    """The compile cache replays the warnings it stored: one made without the strict preload would hide try-only
    calls. Emptied once per work folder, before its first strict build (tools newer than the app's minimum API)."""
    done = scratch / "strict-guards"
    if done.exists():
        return
    for d in [app / ".hvigor", *(p / "build" for p in app.iterdir() if p.is_dir() and not files.is_link(p))]:
        if d.is_dir() and not files.is_link(d):  # the agent writes here: a link or junction is never entered
            files.remove_tree(app, str(d.relative_to(app)))
    _mark(app.parent, done.relative_to(app.parent))


def _mark(root: Path, rel: Path) -> None:
    """harmonify's own mark file `rel` in the scratch folder, which the agent's box writes: a link planted there is
    removed, never written through. Written, so its time is now (emptying an empty file may keep the old one)."""
    files.unlink_beneath(root, rel)
    with os.fdopen(files.open_own(root, rel), "wb") as f:
        f.write(b"harmonify\n")


def home() -> Path:
    """The build home: hvigor's, ohpm's, npm's and pnpm's files for HarmonyOS builds, in the tool folder."""
    from harmonify import toolchain

    return toolchain.tools_dir() / toolchain.BUILD_HOME


def make_home(h: Path) -> Path:
    """The build home `h` and the tool folder above it, private (mode 700), made when missing; the build home is
    harmonify's own folder (Windows makes it private), the tool folder only when it is the default one."""
    own = h.parent == config.default_tools_dir()
    if own:
        config.config_dir()  # made private first: private_dir makes only its own folder private
    config.private_dir(h.parent, own=own)
    return config.private_dir(h, own=True)


# ohpm sends its CONNECT to the proxy itself with ALL_PROXY, as with a lowercase https_proxy
NO_PROXY = {"ALL_PROXY", "all_proxy", "https_proxy", "http_proxy", "no_proxy"}
OWN = ("HVIGOR_USER_HOME", "npm_config_cache", "npm_config_store_dir")  # never the user's


def env(tools: Path, base: dict[str, str], *, jdk: Path | None = None, h: Path | None = None) -> dict[str, str]:
    """The environment of a HarmonyOS build with the tools `tools`: hvigor, ohpm, npm and pnpm keep their files in
    the build home (`h`, by default home()), never the user's ~/.hvigor, ~/.ohpm or npm and pnpm caches: `base` (the
    allowed list; the caller adds the proxy) plus the tools and Java."""
    jdk = jdk or config.java_home()
    h = h or home()
    caches = {"HVIGOR_USER_HOME": str(h / ".hvigor"), "npm_config_cache": str(h / ".npm"),
              "npm_config_store_dir": str(h / ".pnpm-store"), "JAVA_HOME": str(jdk),
              # the SDK hvigor builds with, in <tools>/sdk in both layouts: the Command Line Tools' hvigorw sets it
              # when unset, DevEco Studio's own doesn't (the IDE does), and the allowed list drops the user's value
              "DEVECO_SDK_HOME": str(tools / "sdk")}
    out = {k: v for k, v in base.items() if k not in OWN and not k.startswith("npm_config_") and k not in NO_PROXY}
    # ohpm's home is node's os.homedir(): HOME, or USERPROFILE on Windows, which doesn't move what pnpm keeps under
    # %LOCALAPPDATA% (its cache and state) nor npm's settings under %APPDATA%: those move too
    homes = ("USERPROFILE", "APPDATA", "LOCALAPPDATA") if sys.platform == "win32" else ("HOME",)
    return out | caches | {name: str(h) for name in homes} | {
        "PATH": tool_path(tools, jdk, base.get("PATH", os.environ.get("PATH", "")))}


def tool_path(tools: Path, jdk: Path, rest: str) -> str:
    """PATH for a HarmonyOS build: Java's, node's, ohpm's and hvigorw's folders first, then `rest`."""
    folders = dict.fromkeys(str(p) for p in (jdk / "bin", paths.node_dir(tools), paths.ohpm(tools).parent,
                                             paths.hvigorw(tools).parent))
    return os.pathsep.join([*folders, *([rest] if rest else [])])


def build(app: Path, *, tools: Path | None = None, jdk: Path | None = None,
          base: dict[str, str] | None = None, held: int | None = None, hosts: tuple[str, ...] = FETCH_HOSTS,
          build_hosts: tuple[str, ...] = (), held_to: Baseline = Baseline()) -> Result:
    """Builds `app` under the shared build lock with the configured tools and Java (or `tools`, `jdk`), its build
    home in the tool folder; its own scratch files go in `<app's folder>/.harmonify`. Every build runs code the agent
    may have written (hvigorfile.ts, ohpm hooks), so it runs in harmonify's build box, in two steps: the library
    fetch (ohpm install) reaches only `hosts`, through harmonify's proxy; the build (hvigorw) reaches no network
    (`build_hosts`: the warm-up's, whose fresh build home installs pnpm). Each writes only `app`, its scratch folder
    and the build home. Before it: PINNED restored (`held_to`: the migration's baseline, by default the template's,
    whose lowest API the built app must keep), and a project with ohpm hooks refused. `base`:
    the environment it starts from, by default this process's allowed list; no proxy of it reaches the box. `held`:
    the build lock's descriptor the caller already holds (hmfy build, across its hashes), used instead of taking the
    lock (it isn't reentrant)."""
    from harmonify.system import box

    jdk = jdk or config.java_home()
    sdk = tools or config.harmonyos_tools_dir()
    if not (got := box.available()).ok:
        return Result(False, errors=[REFUSED, f"harmonify's sandbox ({got.mechanism}) can't start on this computer: "
                                              f"{got.why}. {got.fix}".strip()])
    if box.links_blocked():  # its dependencies' links can't be opened: never a failure the code could be changed for
        from harmonify.messages import t

        return Result(False, errors=[REFUSED, f"harmonify's sandbox ({got.mechanism}) can't start on this computer: "
                                              f"{t('box.links_blocked')}. {t('box.links_blocked_fix')}"])
    scratch = app.parent / ".harmonify"
    try:  # the agent writes the work folder: never through a link it put there (box.made refuses one too)
        if files.is_link(app):
            raise OSError(app)
        files.make_beneath(app.parent, Path(scratch.name) / "tmp")
    except OSError:
        return Result(False, errors=[REFUSED, f"{app} or {scratch} is a link or not a folder: remove the link; "
                                              "harmonify builds through none"])
    restore(app, held_to)
    if why := hooks(app):
        return Result(False, errors=[REFUSED, why])
    # tools that know only the app's lowest API: no newer API to guard, no patch. Nor for the oldest tools harmonify
    # supports, whose compiler has no code to patch (a customer's own app below their API still builds with them),
    # nor for the first build of a customer's own project (no level yet): it only has to compile as it is
    first = held_to.min_api is None
    plain = first or huawei.at_minimum(sdk) or huawei.sdk_api(sdk) == held_to.min_api
    # macOS: with the run's marker, so a daemon the build leaves stays the run's (system_env.run_marker)
    base = (system_env.allowed() if base is None else base) | system_env.run_marker()
    make_home(home())
    # harmonify's own program: other boxes find it themselves (box.toolchains), the Windows box doesn't
    readable = (sdk, jdk, *(box.program_paths() if sys.platform == "win32" else ()),
                *(Path(base[k]) for k in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE") if base.get(k)))
    box_ = {"ro": readable, "rw": (app, scratch, home())}
    with (contextlib.nullcontext(held) if held is not None else lock(build_lock(), "build", wait=1800) as fd,
          box.seen((sdk, jdk, app, scratch, home())) as at):
        # every folder the box's programs are given, as they see it (`at`: on Windows, a drive letter each, as no box
        # may read C:\'s root: cmd starts no .bat file there, node's realpath and restool's mkdir fail on its paths)
        # main's for hvigor and ohpm (box_env: the box's own proxy, never the customer's)
        env_ = box_env(env(at(sdk), base, jdk=at(jdk), h=at(home())), at(scratch)) | at.env()
        if sys.platform == "win32":  # a home of the box's own: the real one is unreadable there
            env_ = box.own_home(at(scratch / "home"), env_)
        mods = app / "oh_modules"
        if mods.is_file():  # a plain file there breaks hvigor
            mods.unlink()
        pkgs = [app / "oh-package.json5", *app.glob("*/oh-package.json5")]
        stamp = scratch / "ohpm-installed"  # harmonify's own: when ohpm last fetched (oh_modules' time, before it)
        since = (stamp if stamp.is_file() else mods).stat().st_mtime if mods.is_dir() else 0
        stale = not mods.is_dir() or any(p.stat().st_mtime > since for p in pkgs if p.exists())
        if stale:  # first build, or a dependency was added: fetch libraries (ohpm)
            r = sh([str(paths.ohpm(at(sdk))), "install"], 600, cwd=at(app), env=env_, hold=fd, net=hosts,
                   name="ohpm install", **box_)
            if r.returncode:
                refused = sorted({line.split()[-1] for line in getattr(r, "refused", ()) if line.startswith("DENY")})
                return Result(False, errors=[OHPM_FAILED, at.back(r.stdout + r.stderr)[-3000:] + (
                    f"\nThe build may reach only {', '.join(hosts)}; it was refused {', '.join(refused)}" if refused
                    else "") + _named(r)], named=_own(r, at, readable))
            mods.mkdir(exist_ok=True)  # ohpm makes none when there are no dependencies
            _mark(app.parent, stamp.relative_to(app.parent))
        mark = scratch / "guard-mark"
        files.unlink_beneath(app.parent, mark.relative_to(app.parent))  # never through a link planted on the way
        if plain:  # a later move to newer tools empties the cache on its first strict build
            files.unlink_beneath(app.parent, Path(scratch.name) / "strict-guards")
        else:
            _strict_cache(app, scratch)
        if sys.platform == "win32" and (why := _wrapper_links(sdk, at, app)):
            return Result(False, errors=[REFUSED, why])
        # --no-incremental: the compile's warnings come every build (an incremental one with no change prints none)
        node = " ".join(x for x in (at.env().get("NODE_OPTIONS", ""), f'--require "{at(guards.PRELOAD).as_posix()}"') if x)
        strict = env_ if plain else env_ | {"NODE_OPTIONS": node, "HARMONIFY_GUARD_MARK": str(at(mark))}
        # Windows: hvigor's native module resolver (oxc-resolver) turns a letter's path back into C:'s, which the
        # compile then fails to match against its own (ArkTS: no @Entry in the app's pages); its JS one keeps the letter
        resolver = ("-p", "properties.ohos.nativeResolver=false") if sys.platform == "win32" else ()
        r = sh([str(paths.hvigorw(at(sdk))), "--no-daemon", "--no-incremental", *resolver, "assembleHap"], 900,
               cwd=at(app), env=strict, hold=fd, net=build_hosts, name="hvigor build", **box_)
        out = at.back(re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr))
        named = _own(r, at, readable)
    if r.returncode == 0:
        haps = sorted(app.glob("entry/build/**/outputs/**/*-unsigned.hap"), key=lambda p: p.stat().st_mtime)
        level = held_to.min_api
        problems = [] if level is None else guards.newer_uses(out, app, level)
        if not plain and not mark.exists():
            problems.insert(0, guards.UPDATE)
        if not first and (bad := guards.suppressions(app)):
            problems.append(f"@SuppressWarnings / @Available switch the API check off; remove them (a comment with the "
                            f"word counts too): {', '.join(bad)}")
        if haps and level is not None and guards.hap_min_api(haps[-1]) != level:
            problems.append(f"the app's lowest version must stay API {level}: restore {guards.level_text(level)} "
                            "in build-profile.json5 and change no SDK version")
        # not for a customer's own project as given; a HAP whose level can't be read is a problem already
        libs = guards.emulator_only(haps[-1]) if haps and not first and not problems else []
        if problems or libs:
            for h in haps:  # never installed: a rebuild replays the same warnings and fails again
                h.unlink(missing_ok=True)
            return Result(False, errors=[guards.PHONES.format(libs=", ".join(libs))] if libs else [], api=problems,
                          min_api=level or guards.MIN_API)
        return Result(True, hap=haps[-1] if haps else None, left=template_values_left(app),
                      warnings=[line for line in out.splitlines() if "WARN" in line and "ArkTS" in line])
    lines = out.splitlines()
    keep: list[str] = []
    for i, line in enumerate(lines):
        if "ERROR" in line or "Error Message" in line or "error:" in line:
            keep.extend(lines[i : i + 4])
    said = _named(r).strip()
    return Result(False, errors=(list(dict.fromkeys(keep)) or [out[-6000:]]) + ([said] if said else []), named=named)


def _own(r: subprocess.CompletedProcess, at: Any, readable: tuple[Path, ...]) -> str:
    """_named(r), or "" when all it names are a tool's own errors ("said") about a path in a folder the box only reads
    (`readable` as given, its real path when it is a link, or as the box sees it): a tool's own file failed there (a
    damaged install, a file locked by another program). What the box recorded itself (Seatbelt's, the proxy's) is
    always its own rules."""
    shown = [Path(p) for f in readable for p in (f, f.resolve(), at(f))]
    for entry in getattr(r, "named", [])[1:]:
        op, _, target = entry.partition(" ")
        # a tool's error is read up to a space (denials.PATH): one cut where a read-only folder's path has a space
        if op != "said" or not any(Path(target) == f or Path(target).is_relative_to(f)
                                   or str(f).startswith(f"{target} ") for f in shown):
            return _named(r).strip()
    return ""


def _named(r: subprocess.CompletedProcess) -> str:
    """A failed step's refusals by harmonify's box beyond what every build is refused (sh's `named`), as a line."""
    from harmonify import masking
    from harmonify.system.box import denials

    named = getattr(r, "named", [])
    # the agent's line (denials.blocked) first, then what was refused
    return masking.active().text(f"\n{named[0]}\n{denials.NAMED}{'; '.join(named[1:11])}") if named else ""


def _wrapper_links(tools: Path, at: Any, app: Path) -> str:
    """Windows: the two junctions hvigorw makes in its project's workspace into the tools' hvigor (hvigorw.js: in
    <HVIGOR_USER_HOME>/project_caches/<sha256 of the project's folder, 32 digits>/workspace/node_modules/@ohos,
    hvigor and hvigor-ohos-plugin), made here first as the box sees the folders (`at`): Windows lets a sandboxed program
    make a junction only to a folder it may write (EPERM, measured), and the tools are read only in the box. hvigorw
    keeps one that already names its target. Why the build can't start, "" when it can: the box writes the build home,
    so a link on the way is refused, never followed."""
    import _winapi

    hvigor = paths.hvigor_dir(tools)
    rel = Path(".hvigor", "project_caches", hashlib.sha256(str(at(app)).encode()).hexdigest()[:32], "workspace",
               "node_modules", "@ohos")
    for i in range(1, len(rel.parts) + 1):
        p = home().joinpath(*rel.parts[:i])
        if p.is_symlink() or p.is_junction():
            return f"harmonify's build home holds a link where hvigor keeps its files: {p}"
        p.mkdir(exist_ok=True)
    for name in ("hvigor", "hvigor-ohos-plugin"):
        link, target = home() / rel / name, str(at(hvigor / name))
        if not (hvigor / name).is_dir() or link.is_junction() and os.readlink(link).removeprefix("\\\\?\\") == target:
            continue
        if link.is_junction():
            link.rmdir()  # the junction only
        if not link.exists():  # anything else there: hvigorw replaces it, or says why it can't
            _winapi.CreateJunction(target, str(link))
    return ""


def restore(app: Path, held_to: Baseline = Baseline()) -> None:
    """PINNED as the baseline `held_to` has them (by default harmonify's template), written over whatever the agent
    left (never through a link); one that already is the baseline's is left as it is."""
    if not app.is_dir():  # no project yet: the build itself says so
        return
    for rel in PINNED:
        data = held_to.file(rel)
        if files.read_beneath(app, rel, len(data) + 1) == data:
            continue
        if "/" in rel:
            files.make_beneath(app, Path(rel).parent)
        files.replace_beneath(app, rel, data, 0o644)


def box_env(main: dict[str, str], scratch: Path) -> dict[str, str]:
    """The build box's environment: main's for hvigor and ohpm (box.like_main: the box's own proxy, never the
    customer's), its temp files in `scratch`/tmp."""
    from harmonify.system import box

    return box.own_temp(scratch / "tmp", box.like_main(main, {}))


def hooks(app: Path) -> str:
    """Why the project can't be built because of an oh-package.json5 of its own (not its downloaded libraries): one
    with ohpm "hooks" (a top-level member holding any, read as JSON5: commands ohpm would run during the fetch), or
    one that isn't readable as JSON5 (ohpm can't read it either), named relative to `app`; "" when none."""
    from harmonify.toolchain import json5

    for folder, dirs, names in os.walk(app):
        dirs[:] = [d for d in dirs if d not in SKIP and not os.path.islink(os.path.join(folder, d))]
        if "oh-package.json5" in names:
            p = Path(folder) / "oh-package.json5"
            name = p.relative_to(app).as_posix()
            try:
                held = json5.holds(p.read_text(encoding="utf-8-sig"), "hooks")
            except (OSError, UnicodeDecodeError):
                held = None
            if held is None:
                return f"{name} isn't readable as JSON5: fix it (ohpm can't read it either)"
            if held:
                return (f"{name} has ohpm hooks (commands ohpm would run during the build): remove its \"hooks\"; "
                        "harmonify doesn't build a project with ohpm hooks")
    return ""


def sh(argv: list[str], timeout: float, *, cwd: Path, env: dict[str, str], hold: int | None = None,
       net: tuple[str, ...] = (), ro: tuple[Path, ...] = (), rw: tuple[Path, ...] = (),
       name: str = "", loopback: bool = True) -> subprocess.CompletedProcess:
    """`argv` in harmonify's build box: reading `ro`, writing `rw`, reaching `net` through harmonify's proxy (none:
    no network), with `env` only, and the Gradle box's loopback (hvigor's daemon and its client, when a project or
    tool asks for one; never this computer's listeners; `loopback` off for a command that starts no server). A stop
    of the caller (Ctrl+C) ends the command with it. Its output in stdout (stderr joined); `refused`: the proxy's
    decisions; `named`: what the box refused it beyond what every build is (denials.ended, its record `name`).
    POSIX: the build lock's descriptor `hold` goes down, so a killed caller leaves the build its lock."""
    from harmonify.system import box
    from harmonify.system.box import denials

    if net:  # ohpm's config in the build home names the box's proxy first
        argv = [sys.executable, "-I", "-c", OHPM, *argv] if os.name == "nt" else ["/bin/sh", "-c", OHPM_SH, "ohpm", *argv]
    policy = box.Policy(ro=ro, rw=rw, net="fetch" if net else "none", hosts=net, loopback=loopback, env=env, cwd=cwd)
    try:
        p = box.popen(policy, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      **({"pass_fds": (hold,)} if hold is not None and os.name != "nt" else {}))
    except box.LinkedFolder as e:  # a link the agent put where the build writes: its to remove
        return subprocess.CompletedProcess(argv, 1, f"harmonify: refused: {e}\n", "")
    import psutil

    proc = None  # the command's identity while it surely runs: a reused PID is never taken for it at the limit
    with contextlib.suppress(psutil.Error, OSError):  # one the AI tool's sandbox refuses: the command alone at the limit
        proc = psutil.Process(p.pid)
    stopped = False
    try:
        out = p.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        stopped = True
        # macOS's box ends only its command (hvigorw, a shell script): its node children would keep the pipe open
        # shortcut: a child forked between the listing and the kill escapes; suspend the tree first if one ever does
        left = []
        with contextlib.suppress(psutil.Error, OSError):
            if proc is not None and p.poll() is None:  # one reaped already (a fetch box's proxy waits on it): no tree
                left = proc.children(recursive=True)
        p.kill()
        for c in left:
            with contextlib.suppress(psutil.Error):
                c.kill()
        try:
            out = p.communicate(timeout=LEFT)[0]
        except subprocess.TimeoutExpired:  # one that left the tree before the stop holds the pipe: its output is lost
            p.wait()
            out = b""
        out += f"\nharmonify: the build was stopped after {int(timeout)} s".encode()
    except BaseException:
        p.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(LEFT)
        raise
    code = (p.returncode or 1) if stopped else p.returncode  # a stopped build never passes, whatever its command said
    r = subprocess.CompletedProcess(argv, code, out.decode("utf-8", "replace"), "")
    r.refused = list(p.box_proxy.lines) if hasattr(p, "box_proxy") else []  # type: ignore[attr-defined]
    said = [line for line in r.stdout.splitlines() if denials.SAID.search(line)]
    r.named = denials.ended(p, policy, name or Path(argv[-1]).name, said, failed=code != 0)  # type: ignore[attr-defined]
    return r


def result_of(out: str, failed: str) -> Result:
    """The Result the JSON entry printed as `out`'s last line; a failed one with NO_RESULT and `failed` when there is
    none. Its boxes' records (main's `box`) go into this process's run records."""
    from harmonify.system.box import denials

    last = (out.strip().splitlines() or [""])[-1]
    try:
        data = json.loads(last)
        for fields in data.get("box", ()):
            denials.record(fields)
        return Result(bool(data["ok"]), Path(data["hap"]) if data.get("hap") else None, list(data["errors"]),
                      list(data["api"]), list(data["left"]), list(data["warnings"]),
                      int(data.get("min_api", guards.MIN_API)), str(data.get("named", "")))
    except (ValueError, KeyError, TypeError):
        return Result(False, errors=[NO_RESULT, failed])


def main(argv: list[str]) -> None:
    """`<app> [<harmonify-data>]`: the build with the configured settings, held to that migration's baseline (the
    template's without one); its boxes' records (denials) in the entry, for the run's.
    shortcut: this process reads no system log (its builds' own errors and the proxy only), as the agent's own last
    build of the same code did read it; share the run's reader if a final build's Seatbelt-only refusals matter."""
    from harmonify.system.box import denials

    found: list[dict] = []
    denials.to(found.append, log=False)
    r = build(Path(argv[0]).resolve(), held_to=baseline.read(Path(argv[1]) if argv[1:] else None))
    denials.to(None)
    print(json.dumps(asdict(r) | {"hap": str(r.hap) if r.hap else None, "box": found}), flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
