"""Builds an iOS original's debug app from harmonify's own copy of the project, inside android.build.step3's frame;
the record keeps its neutral `android_build` key. xcodebuild leaves the .app even when the build fails: only exit
code 0 with "** BUILD SUCCEEDED **" is a build."""

from __future__ import annotations

import contextlib
import os
import plistlib
import re
import secrets
import shutil
import stat
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import IO

from harmonify import config, masking
from harmonify.agent.hmfy import locks
from harmonify.android import build
from harmonify.android.build import DiskFull, Result, _Step
from harmonify.ios import artifacts, mise, project, tuist
from harmonify.messages import t
from harmonify.migration import layout, records
from harmonify.migration import git_history
from harmonify.migration.layout import Migration
from harmonify.system import box, disk, files, network
from harmonify.system import env as system_env
from harmonify.toolchain import hvigor, xcode

LOG = build.LOG
XCODEBUILD = "/usr/bin/xcodebuild"
SUCCEEDED = "** BUILD SUCCEEDED **"
ERRORS = re.compile(r".*?\berror: ")  # clang's and Swift's `path:line:col: error: …`, xcodebuild's own `error: …`
PRODUCTS = "Build/Products/Debug-iphonesimulator"
IPHONE_PRODUCTS = "Build/Products/Debug-iphoneos"
# no AI round can install tuist
NO_TUIST = "this is a Tuist project, and tuist isn't installed on this computer"
# macOS refuses the sandbox tuist compiles its manifests in, inside harmonify's box
TUIST_BOXED = "this is a Tuist project, and tuist can't run in harmonify's sandbox"
TUIST_INSTALLED = "android-build/tuist-installed"  # the hash of what the build copy's last `tuist install` read
PACKAGES = "SourcePackages"  # in DerivedData: the Swift packages a build resolves, or (_resolve) finds resolved
# what xcodebuild prints only in macOS's box, after NSLog's own start: kept out of the build-fix agent's copy, so its
# input is what an unboxed build gives it
BOXED_ONLY = (" DVTFilePathFSEvents: Failed to start fs event stream.",
              "[MT] DVTDeveloperPaths: Failed to get length of DARWIN_USER_CACHE_DIR from confstr(3), error = Error "
              'Domain=NSPOSIXErrorDomain Code=5 "Input/output error". Using NSCachesDirectory instead.')
NSLOG = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} xcodebuild\[\d+:\d+\] ")  # NSLog's line start
# Xcode's and Swift's own sandboxes: macOS refuses a sandbox inside any restrictive one (measured: one deny is
# enough), so in harmonify's build box each is off and the box holds them instead. A build outside the box keeps them
NO_OWN_SANDBOX = ("ENABLE_USER_SCRIPT_SANDBOXING=NO", "OTHER_SWIFT_FLAGS=$(inherited) -disable-sandbox",
                  "-IDEPackageSupportDisableManifestSandbox=YES", "-IDEPackageSupportDisablePluginExecutionSandbox=YES")
# every target keeps its own products folder (CocoaPods' scripts name them) unless a HARMONIFY_PRODUCTS_<project>
# setting moves its whole project: the scheme's settings list only its own targets, never the frameworks and
# extensions they build first (measured, Xcode 27), which must stay beside the app
OWN_FOLDERS = ("HARMONIFY_PROJECT=$(PROJECT_NAME:c99extidentifier)",
               "CONFIGURATION_BUILD_DIR=$(HARMONIFY_PRODUCTS_$(HARMONIFY_PROJECT):default=$(inherited))")
SETTINGS_OF = "Build settings for action build and target "  # -showBuildSettings's line before each target's
SETTING = re.compile(r"([A-Za-z0-9_]+) = (.*)")
ENTITLEMENTS = "original-entitlements.plist"  # in records/: what an iPhone build's app asks for
GOAL, WORD = "agent/build-goal-ios.md", "ios_build"
IPHONE_NOTE = "agent/build-goal-iphone.md"  # after GOAL when the build is for an iPhone


def ios_kind(record: dict[str, object]) -> str:
    """Where this migration's original runs, kept from its start; a record without `run.ios_device` is the
    Simulator."""
    run = record.get("run")
    return "iphone" if isinstance(run, dict) and run.get("ios_device") == "iphone" else "simulator"


def products(kind: str) -> str:
    return IPHONE_PRODUCTS if kind == "iphone" else PRODUCTS


def derived(m: Migration) -> Path:
    return m.data / "android-build" / "DerivedData"


def box_policy(copy: Path, dd: Path, home: Path, developer: str, env: dict[str, str], hosts: tuple[str, ...],
               cwd: str | None, ro: tuple[Path, ...] = (), rw: tuple[Path, ...] = ()) -> box.Policy:
    """The build box of an xcodebuild of build-copy/: it reaches only the hosts of the Swift packages the ORIGINAL
    project names (never one the agent added). Downloaded toolchains (the Metal compiler) are named to the build by
    Xcode's own variables, as Swift Build does when it can't ask Apple's asset service, which no box reaches."""
    own_env = {"HOME": str(home), "CFFIXED_USER_HOME": str(home), "TMPDIR": str(home / "tmp")}
    if toolchains := xcode.downloaded_toolchains(developer):
        own_env |= {"EXTERNAL_TOOLCHAINS_DIR": ":".join(folder for _, folder in toolchains),
                    "TOOLCHAINS": " ".join(ident for ident, _ in toolchains) + " $(inherited)"}
    return box.Policy(ro=(Path(developer), *(Path(folder) for _, folder in toolchains), *ro), rw=(copy, dd, home, *rw),
                      net="fetch" if hosts else "none", hosts=hosts,
                      env=box.like_main(env, own_env), cwd=Path(cwd) if cwd else copy)


def command(marker: Path, scheme: str, dd: Path, moved: tuple[str, ...] = (),
            boxed: bool = True, kind: str = "simulator") -> tuple[list[str], str | None]:
    """xcodebuild's debug build of `scheme` and the folder it runs in. Simulator builds are signed ad-hoc: an unsigned
    app has no entitlements, so one that opens its App Group container crashes. Packages are resolved (a project
    without a committed Package.resolved can't build with resolution off). An iPhone build is unsigned, signed
    outside the box."""
    flags, cwd = project._flags(marker)
    # the Simulator as the destination, never -sdk: that makes every target the Simulator's, a package's Swift macros
    # too, which the compiler runs on the Mac; xcodebuild refuses -arch beside a destination
    iphone = kind == "iphone"
    signing = ("CODE_SIGNING_ALLOWED=NO",) if iphone else (
        "CODE_SIGN_STYLE=Manual", "CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM=", "PROVISIONING_PROFILE_SPECIFIER=")
    return [XCODEBUILD, "build", *flags, "-scheme", scheme, "-destination", project.DEVICE if iphone else project.SIMULATOR,
            "ARCHS=arm64", "-configuration", "Debug", "-derivedDataPath",
            str(dd), "-clonedSourcePackagesDirPath", str(dd / PACKAGES),
            "-packageCachePath", str(dd / "package-cache"), "-skipMacroValidation",
            "-skipPackagePluginValidation", *signing, *(NO_OWN_SANDBOX if boxed else ()), *OWN_FOLDERS,
            *(f"HARMONIFY_PRODUCTS_{name}={dd / products(kind)}" for name in moved)], cwd


def _targets(settings: list[str]) -> list[dict[str, str]]:
    targets: list[dict[str, str]] = []
    for line in settings:
        if line.startswith(SETTINGS_OF):
            targets.append({})
        elif targets and (m := SETTING.fullmatch(line.strip())):
            targets[-1][m[1]] = m[2]
    return targets


def _moved(settings: list[str], dd: Path, kind: str = "simulator") -> tuple[str, ...]:
    """The projects (HARMONIFY_PROJECT) of the scheme's apps that the build would put anywhere but PRODUCTS, where
    the app is looked for, from xcodebuild's -showBuildSettings lines."""
    where = os.path.realpath(dd / products(kind))
    # Xcode's identifier keeps letters of any script (PROJECT_NAME:c99extidentifier): never an = or a space
    return tuple(dict.fromkeys(
        t["HARMONIFY_PROJECT"] for t in _targets(settings)
        if t.get("PRODUCT_TYPE") == project.APP and t.get("HARMONIFY_PROJECT", "").isidentifier()
        and os.path.realpath(t.get("CONFIGURATION_BUILD_DIR") or where) != where))


def _keep_entitlements(m: Migration, settings: list[str], app_id: str) -> None:
    """What the app target asks for, kept for its signing on the iPhone: an unsigned build writes none."""
    from harmonify.ios import signing

    apps = [t for t in _targets(settings) if t.get("PRODUCT_TYPE") == project.APP]
    target = next((t for t in apps if t.get("PRODUCT_BUNDLE_IDENTIFIER") == app_id), apps[0] if apps else {})
    try:
        asked = signing.requested(target, m.build_copy)
    except (OSError, ValueError) as e:  # an entitlements file the project names but lacks: signed with none
        LOG.warning(f"the app's entitlements couldn't be read: {e}")
        asked = {}
    files.atomic_write(m.records / ENTITLEMENTS, plistlib.dumps(asked), mode=0o600, prefix=".entitlements-")


def _failed(text: str) -> Result:
    return Result(False, "failed")


def run(s: _Step, module: str, scheme: str, agent_out: bool = False) -> Result:
    """One xcodebuild of build-copy/ under the shared build lock. The project as the customer gave it builds outside
    harmonify's box, as their own Xcode builds it; a copy the build-fix agent may have written, in the box. A low disk
    raises DiskFull; build-copy/ replaced, files.Replaced."""
    m = s.m
    x = xcode.installed()
    if x is None:  # removed since the start's check
        return Result(False, "failed", summary="Xcode isn't installed", text="Xcode isn't installed",
                      agent="Xcode isn't installed")
    files.check(m.build_copy)
    boxed = build._must_box(m)
    if (link := _linked(m.build_copy, module)) is not None:
        why = f"{link} is a link: harmonify builds only the project's own files, never through a link"
        return Result(False, "failed", summary=why, text=why, agent=why)
    if boxed and tuist.is_tuist(m.original / Path(module).parent):  # before _resolve's wait: it can't build anyway
        return Result(False, "failed", summary=TUIST_BOXED, text=TUIST_BOXED, agent=TUIST_BOXED)
    config.private_dir(m.data / "android-build", own=True)  # the agent's good app: the withheld values in it
    files.make_beneath(m.data, derived(m).relative_to(m.data))
    hosts = tuple(project.package_hosts(m.original))
    if boxed and hosts:  # before the build lock: no other build waits on its downloads
        _resolve(m, module, scheme, x.developer)
    t0 = time.monotonic()
    n = 1 + sum(r.get("type") == "android-build" for r in records.read(m))
    files.make_beneath(m.data, m.logs.relative_to(m.data))
    kind = ios_kind(s.record)
    argv, cwd = command(m.build_copy / module, scheme, derived(m), boxed=boxed, kind=kind)
    env = network.child_env(system_env.allowed()) | {"DEVELOPER_DIR": x.developer}
    if boxed:
        files.make_beneath(m.data, "android-build/home/tmp")  # the build's own home: removed with android-build/
        home = m.data / "android-build/home"
        # build-copy/.git names the Git history: a Run Script phase that runs git reads it
        policy = box_policy(m.build_copy, derived(m), home, x.developer, env, hosts, cwd,
                            ro=git_history.history_reads(m), rw=git_history.history_writes(m))
    else:  # the customer's own trust in mise, for the copies of the configs they trusted
        if (mise_program := mise.program()) and not build.writable_by_ai(m, mise_program) and \
                (trusted := mise.trusted_copies(mise_program, str(s.record.get("project") or ""),
                                                _app_folder(s.record, module), m.build_copy, env)):
            env |= {"MISE_TRUSTED_CONFIG_PATHS": os.pathsep.join(trusted)}
        policy = box.Policy(env=env, cwd=Path(cwd) if cwd else m.build_copy)
    log, left_out = m.logs / f"ios-build-{n}.log", boxed_only if sys.platform == "darwin" else None
    settings: list[str] = []
    agent = build.agent_output(m.build_copy) if agent_out else None
    try:
        # tuist's install, before the build lock: it downloads for minutes
        r = _tuist(s, module, policy, log, agent, install=True)
        with locks.lock(hvigor.build_lock(), "ios build", wait=build.MINUTES * 60) if r is None else \
                contextlib.nullcontext():
            if r is None and (low := disk.low(build._disks(m))):
                raise DiskFull(*low[0])
            # an earlier build's products (a failed build leaves its .app too) never pass for this build's
            files.remove_tree(m.data, (derived(m) / products(kind)).relative_to(m.data).as_posix())
            # the build's own settings first, as a build (log, box, its refusals named): a read that fails is the
            # build's failure, never a build whose app could land where the build-fix agent reads it
            r = r or _tuist(s, module, policy, log, agent, install=False)
            for cached in (False, True) if r is None else ():  # tuist's failure is the build's
                settings.clear()
                r = build._process(m, s.run, [argv[0], "-showBuildSettings", *argv[2:]], log, time.time(),
                                   masking.active(), agent, judged=_failed, errors=ERRORS, policy=policy,
                                   label=f"iOS build settings with Xcode: scheme {scheme}", left_out=left_out,
                                   boxed=boxed,
                                   seen=lambda line: settings.append(line) if SETTINGS_OF in line or " = " in line else None)
                if r.ok or cached or not artifacts.fetch(m.data, derived(m) / "package-cache", r.text, policy.hosts):
                    break
            assert r is not None
            if r.ok and kind == "iphone":
                _keep_entitlements(m, settings, str(s.record.get("app_id") or ""))
            if r.ok:
                if agent is not None:  # the agent's copy holds the build's output, never the settings'
                    agent.close()
                    agent = build.agent_output(m.build_copy)
                argv = command(m.build_copy / module, scheme, derived(m), _moved(settings, derived(m), kind), boxed,
                               kind)[0]
                r = build._process(m, s.run, argv, log, time.time(), masking.active(), agent, judged=_failed,
                                   errors=ERRORS, label=f"iOS build with Xcode: scheme {scheme}", policy=policy,
                                   left_out=left_out, boxed=boxed)
    finally:
        if agent is not None:
            agent.close()
    if r.ok and SUCCEEDED not in r.text:  # its own word, never the .app it leaves anyway
        r = replace(r, ok=False, kind="failed", summary=build._summary(r.text.splitlines(), ERRORS))
    records.append(m, "android-build", n=n, ok=r.ok, kind=r.kind, minutes=round((time.monotonic() - t0) / 60, 1),
                   **({"agent": True} if agent_out else {}))
    return r


def _app_folder(record: dict, module: str) -> Path:
    """The folder of the app target's own Xcode project (scan's `target`), where its build phases run: a workspace at
    the top may build an app from ios/App.xcodeproj. Else the selected project's or workspace's."""
    target = record.get("target")
    where = Path(str(target[0])) if isinstance(target, list) and target else Path(module)
    return where.parent if not where.is_absolute() and ".." not in where.parts else Path(module).parent


def _tuist(s: _Step, module: str, policy: box.Policy, log: Path, agent: IO[str] | None, install: bool) -> Result | None:
    """A Tuist project's dependencies (`install`) or Xcode files made again in build-copy/ with the customer's tuist,
    outside the box: build-copy/ never holds the original's Tuist/.build, and the generated files name it by its full
    path. None when done or not a Tuist project, else the failure."""
    folder = Path(module).parent.as_posix()
    if not tuist.is_tuist(s.m.original / folder):
        return None
    # mise and tuist run outside the box: never one an AI command could have replaced
    if (mise_program := mise.program()) and build.writable_by_ai(s.m, mise_program):
        return _unsafe(mise_program)
    project_folder = str(s.record.get("project") or "")
    if (program := tuist.program(os.path.join(project_folder, folder) if project_folder else "", mise_program)) is None:
        return Result(False, "failed", summary=NO_TUIST, text=NO_TUIST, agent=NO_TUIST)
    if build.writable_by_ai(s.m, program):
        return _unsafe(program)
    cache = s.m.data / "android-build/home/.cache"
    files.make_beneath(s.m.data, cache.relative_to(s.m.data))
    policy = replace(policy, cwd=s.m.build_copy / folder,
                     env=policy.env | {"XDG_CACHE_HOME": str(cache)})
    want = tuist.inputs(s.m.build_copy, folder) if install else ""
    if install and files.read_beneath(s.m.data, TUIST_INSTALLED, 100) == want.encode() and \
            tuist.installed(s.m.build_copy, folder):
        return None
    if install and (low := disk.low(build._disks(s.m))):
        raise DiskFull(*low[0])
    step = ["install"] if install else ["generate", "--no-open"]
    r = build._process(s.m, s.run, [program, *step], log, time.time(), masking.active(), agent, judged=_failed,
                       errors=ERRORS, label=f"Tuist: {step[0]}", policy=policy, boxed=False)
    if not r.ok:
        return r
    if install:
        files.atomic_write(s.m.data / TUIST_INSTALLED, want.encode(), mode=0o600, prefix=".tuist-installed-")
    return None


def _unsafe(program: str) -> Result:
    why = f"{program} is where an AI command may write, so harmonify doesn't run it outside its build box"
    return Result(False, "failed", summary=why, text=why, agent=why)


def _resolve(m: Migration, module: str, scheme: str, developer: str) -> None:
    """A boxed build's Swift packages, the ORIGINAL's, resolved outside the box (Xcode downloads a binary package
    itself, past the box's proxy). Only when nothing is there: never into a folder or through a link a boxed build
    left (a write outside the box)."""
    if os.path.lexists(packages := derived(m) / PACKAGES):
        return
    if err := project.resolve(m.original, m.original / module, scheme, packages, developer, build.MINUTES * 60):
        # what it fetched stays: an error in one package (a local one's path) leaves the others' downloads
        LOG.warning(f"Swift packages not all resolved outside the build box: {err}")


def boxed_only(line: str) -> bool:
    return (m := NSLOG.match(line)) is not None and line[m.end():] in BOXED_ONLY


def _linked(copy: Path, module: str) -> str | None:
    """The first link on `module`'s path in `copy` (the folders on the way and the marker itself), relative; None."""
    parts = Path(module).parts
    for i in range(1, len(parts) + 1):
        if files.is_link(copy.joinpath(*parts[:i])):
            return Path(*parts[:i]).as_posix()
    return None


def _product(m: Migration, app_id: str, kind: str = "simulator") -> Path | None:
    """The .app the build wrote whose bundle ID is the app's (any, when the record has none)."""
    try:
        apps = sorted(p for p in (derived(m) / products(kind)).iterdir() if p.suffix == ".app" and p.is_dir()
                      and not p.is_symlink())
    except OSError:
        return None
    for p in apps:
        try:
            found = plistlib.loads((p / "Info.plist").read_bytes()).get("CFBundleIdentifier")
        except (OSError, plistlib.InvalidFileException, ValueError, AttributeError):
            continue
        if not app_id or found == app_id:
            return p
    return None


def _copy(app: Path, root: Path, rel: str) -> None:
    """`app` copied to `root`/`rel` by a temp folder renamed over the old one, never through a link; links in the app
    are copied as links."""
    tmp = f"{rel}.tmp-{secrets.token_hex(4)}"
    try:
        src = files.open_root(app)
        try:
            dst = files._folder_beneath(root, Path(tmp).parts, True)
            assert isinstance(src, int) and isinstance(dst, int)  # shortcut: POSIX only, as xcodebuild is macOS's
            try:
                _tree(src, dst)
            finally:
                os.close(dst)
        finally:
            if isinstance(src, int):
                os.close(src)
        files.remove_tree(root, rel)
        files.rename_beneath(root, tmp, root, rel)
    finally:
        files.remove_tree(root, tmp)


def _tree(src: int, dst: int) -> None:
    """The folder `src`'s entries made in the empty folder `dst`, never through a link; a FIFO or socket is left out.
    `dst` gets `src`'s bits last: a read-only folder is filled first."""
    folder = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    for name in os.listdir(src):
        mode = os.stat(name, dir_fd=src, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            os.symlink(os.readlink(name, dir_fd=src), name, dir_fd=dst)
        elif stat.S_ISDIR(mode):
            os.mkdir(name, 0o700, dir_fd=dst)
            s = os.open(name, folder, dir_fd=src)
            try:
                d = os.open(name, folder, dir_fd=dst)
                try:
                    _tree(s, d)
                finally:
                    os.close(d)
            finally:
                os.close(s)
        elif stat.S_ISREG(mode):
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src), "rb") as f, \
                    os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                                      dir_fd=dst), "wb") as out:
                shutil.copyfileobj(f, out)
                os.fchmod(out.fileno(), stat.S_IMODE(os.fstat(f.fileno()).st_mode) & 0o777)
    os.fchmod(dst, stat.S_IMODE(os.fstat(src).st_mode) & 0o777)


def _sweep(m: Migration) -> None:
    """Deletes the temp folders a killed _copy left in records/ (android-build/ goes whole with step 3)."""
    for stale in m.records.glob(f"{build.ORIGINAL_APP}.tmp-*"):
        with contextlib.suppress(OSError):  # one that can't go never stops the build
            files.remove_tree(m.data, f"records/{stale.name}")


def _built(s: _Step, r: Result, scheme: str, app: Path | None = None) -> None:
    """`app`: the build-fix agent's last good .app (harmonify's own copy); else the build's own."""
    m = s.m
    app_id = str(s.record.get("app_id") or "")
    app = app or _product(m, app_id, ios_kind(s.record))
    if app is None:
        LOG.warning(f"the build passed but gave no .app of {app_id or 'the app'}")
        return build._fallback(s, "failed", replace(r, summary=f"the build gave no app of {app_id or 'the app'}"))
    _copy(app, m.data, f"records/{build.ORIGINAL_APP}")  # before the outcome: a recorded success has its app
    x = xcode.installed()
    rec = build._record(m, outcome="built", why="", variant=scheme, xcode=x.version if x else None, error=None)
    layout.write_record(m, {k: v for k, v in rec.items() if k != "source_apk_failed"} | {"source_apk_built": True})
    LOG.info(f"the iOS app is built ({scheme}, {app_id})")
    if s.state is not None:
        s.state.built = scheme  # type: ignore[attr-defined]


def _pods(m: Migration, module: str) -> bool:
    """The selected app uses CocoaPods and its pods aren't installed as its Podfile.lock says (some apps commit part
    of Pods/). harmonify doesn't install pods, so the build fails on them."""
    selected = m.build_copy / module
    folder = selected.parent
    if not (folder / "Podfile").is_file() or not _uses_pods(selected):
        return False
    lock, manifest = folder / "Podfile.lock", folder / "Pods/Manifest.lock"
    if not lock.is_file() or not manifest.is_file() or lock.read_bytes() != manifest.read_bytes():
        return True
    text = lock.read_text(encoding="utf-8", errors="replace")
    made = re.search(r"^COCOAPODS: (\d+)\.(\d+)", text, re.M)
    if made is None or (int(made[1]), int(made[2])) < (1, 6):  # before 1.6 a binary-only pod got no folder
        return False
    listed = re.match(r"PODS:\n((?:  .*\n)*)", text)
    pods = set(re.findall(r'^  - "?([^/ "]+)', listed[1] if listed else "", re.M))
    # a pod's folder is its name, or with a suffix when it's built more than once (`-iOS`, `-macOS`, `.default`)
    owners = {max((p for p in pods if d.name == p or d.name.startswith((p + "-", p + "."))), key=len, default="")
              for d in (folder / "Pods/Target Support Files").glob("*")}
    return not pods <= owners


def _uses_pods(selected: Path) -> bool:
    """CocoaPods integrated the selected project (its "Check Pods Manifest.lock" build phase), or made the selected
    workspace (Pods/Pods.xcodeproj in it)."""
    workspace = selected.suffix == ".xcworkspace"
    try:
        text = (selected / ("contents.xcworkspacedata" if workspace else "project.pbxproj")).read_text(
            encoding="utf-8", errors="replace")
        return ("Pods/Pods.xcodeproj" if workspace else "Check Pods Manifest.lock") in text
    except OSError:
        return False


def _agent_build(s: _Step, module: str, scheme: str, svc: object) -> tuple[bool, str]:
    """The build-fix agent's `harmonify-build build`. A success keeps its .app with the snapshot taken as the build
    started. build-copy/ replaced at any point halts the round."""
    try:
        return _agent_build_once(s, module, scheme, svc)
    except files.Replaced as e:
        return svc.halt(e, build.REPLACED_STOP)  # type: ignore[attr-defined]


def _agent_build_once(s: _Step, module: str, scheme: str, svc: object) -> tuple[bool, str]:
    from harmonify.migration import build_fix

    m, tail = s.m, "\nFull output: " + build_fix.OUTPUT
    snap = build_fix.snapshot(m.build_copy, s.fixer.skip)  # type: ignore[attr-defined]
    try:
        r = run(s, module, scheme, agent_out=True)
    except DiskFull as e:
        return svc.halt(e, build.DISK_STOP)  # type: ignore[attr-defined]
    if not r.ok:
        if build._network(s, r.text) == "network":  # no change to the project can fix it: harmonify waits
            return svc.halt(r, build.NETWORK_STOP)  # type: ignore[attr-defined]
        return False, "BUILD FAILED\n" + r.agent + tail
    if (app := _product(m, str(s.record.get("app_id") or ""), ios_kind(s.record))) is None:
        return False, "BUILD FAILED: the build passed but wrote no app with the project's bundle identifier"
    files.unlink_beneath(m.data, "android-build/ok.snapshot")  # first: a kill never pairs it with another app
    _copy(app, m.data, "android-build/ok.app")
    files.atomic_write(m.data / "android-build/ok.snapshot", snap.encode(), mode=0o600, prefix=".ok-snapshot-")
    return True, "BUILD OK" + tail


# Xcode 27's words for a Swift package it couldn't fetch: the host it couldn't connect to; and, with no host named,
# a clone that never started because the host's name didn't resolve
NO_CONNECT = re.compile(r"unable to access 'https://[^'\n]*': Failed to connect to ([A-Za-z0-9.-]+) port 443 ")
NO_CLONE = "config --get remote.origin.url' failed: fatal: cannot change to"
# the build failed on its pods: CocoaPods' own manifest check, or a pods' settings file Xcode couldn't open or
# include from the app's own .xcconfig; a path may hold an apostrophe
PODS_FAILED = re.compile(r"The sandbox is not in sync with the Podfile\.lock\.|"
                         r"Unable to open base configuration reference file '[^\n]*/Pods/Target Support Files/|"
                         r"could not find included file '(?:[^\n]*/)?Pods/Target Support Files/")


def _package_hosts(m: Migration, text: str) -> list[str]:
    """The package hosts a failed build's output blames: the ones it names, else the original's own when a
    package's clone never started. None for any other failure: that one is the build-fix agent's."""
    return NO_CONNECT.findall(text) or (project.package_hosts(m.original) if NO_CLONE in text else [])


def _loop(s: _Step, module: str, scheme: str) -> None:
    """harmonify's build, then the build-fix agent's rounds when fix_original_build allows it, until a good .app or
    the source-only fallback."""
    _sweep(s.m)
    while True:
        r = run(s, module, scheme)
        if r.ok:
            return _built(s, r, scheme)
        # the AI may not install pods either: no paid round can fix it; in a copy the agent wrote, its repair goes on
        if not build._agent_wrote(s.m) and PODS_FAILED.search(r.text) and _pods(s.m, module):
            LOG.warning("CocoaPods' pods aren't installed as its Podfile.lock says: harmonify doesn't install pods")
            if s.state is not None:
                s.state.say(t("ios_build.no_pods"))  # type: ignore[attr-defined]
            return build._fallback(s, "failed", r)
        if not build._agent_wrote(s.m) and r.text == NO_TUIST:  # as pods: no paid round can install it
            return build._fallback(s, "no_tuist", r)
        if r.text == TUIST_BOXED:  # no network wait: no build of this copy can run tuist
            return build._fallback(s, "tuist_fix", r)
        net = build._network(s, r.text, _package_hosts(s.m, r.text))
        if net == "network":  # Swift packages can't be fetched: wait, then build again
            build._wait(s)
            continue
        # one host down while the AI's answers: no paid round can reach it; in a copy the agent wrote, its to fix
        if net and not build._agent_wrote(s.m):
            return build._fallback(s, "unreachable", r, host=net)
        if tuist.is_tuist(s.m.original / Path(module).parent):  # the AI's builds are boxed: TUIST_BOXED
            return build._fallback(s, "tuist_fix", r)
        if (why := build._fix_refused(s)) is not None:
            return build._fallback(s, why, r)
        if (x := xcode.installed()) is not None and x.major < xcode.BOX_MAJOR:  # the AI's copy builds only in the box
            return build._fallback(s, "xcode_old", r, text=x.version)
        out = build._fix(s, module, scheme, lambda svc: _agent_build(s, module, scheme, svc), goal=GOAL, word=WORD,
                         **({"note": IPHONE_NOTE} if ios_kind(s.record) == "iphone" else {}))
        if out.apk is not None:  # type: ignore[attr-defined]
            return _built(s, r, scheme, app=out.apk)  # type: ignore[attr-defined]
        if out.why:  # type: ignore[attr-defined]
            return build._fallback(s, out.why, r, text=out.text)  # type: ignore[attr-defined]


def step3(m: Migration, run: object, state: object, backend: object = None,
          relay: object = None) -> tuple[str, str] | None:
    """android.build.step3 with the xcodebuild loop."""
    return build.step3(m, run, state, backend, relay, loop=_loop, word=WORD)

