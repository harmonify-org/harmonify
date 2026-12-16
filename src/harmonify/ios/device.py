"""The original iOS app in the run's own iOS Simulator, made for the iPhone that fits the app best and deleted at the
run's end, with WebDriverAgent started in it. WebDriverAgent is started again before each round but the first: it
keeps every connection's file descriptor until it ends and, after about 2,500, resets every one.

On the customer's iPhone (`harmonify config ios_device`) the original is signed under harmonify's bundle ID for their
Apple team and installed for the run, under the phone's run lock; at the end its keychain items (the test account's
login among them) are cleared by harmonify's stub signed as it, then it is deleted. harmonify's own small app stays,
so the phone keeps trusting the team."""

from __future__ import annotations

import contextlib
import plistlib
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from harmonify import config
from harmonify.android.build import ORIGINAL_APP
from harmonify.devices import choice, iphone, simulator, wda
from harmonify.ios.build import ENTITLEMENTS, ios_kind
from harmonify.migration import layout, records
from harmonify.migration.layout import Migration
from harmonify.system import files
from harmonify.toolchain import xcode

INSTALL_SECONDS = 300
LOG = "wda.log"  # WebDriverAgent's output, in the migration's logs folder
RESTART = threading.Lock()  # one stop and start of WebDriverAgent at a time: a round's again() or a wda-restart
SLOTS = 3  # the apps a free Apple team runs on one phone at once: harmonify's own, the original and WebDriverAgent
SIGNED = "iphone"  # in records/, kept from both AI tools: the original and the stub signed for the iPhone
_held: dict[str, tuple[Path, int]] = {}  # UDID -> this run's lock of that iPhone


@dataclass
class Device:
    udid: str  # the run's Simulator
    port: int  # its WebDriverAgent's, on this computer
    bundle: str  # the original app's bundle ID
    display: str = ""  # simulator.display's argument for this device's screenshots (the round's values)
    fresh: bool = True  # its WebDriverAgent was started for the coming round (start's): again() keeps that one
    kind: str = "simulator"  # or "iphone": udid is then the customer's phone, bundle harmonify's for the app
    wda: str = ""  # on the iPhone: WebDriverAgent's bundle ID (harmonify's, the customer's team)


def _info(app: Path) -> dict:
    try:
        info = plistlib.loads((app / "Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    return info if isinstance(info, dict) else {}


def bundle_id(m: Migration) -> str:
    """The built original's bundle ID (its Info.plist); "" without one."""
    found = _info(m.records / ORIGINAL_APP).get("CFBundleIdentifier")
    return found if isinstance(found, str) else ""


def _iphone(info: dict) -> bool:
    """Whether the app runs on an iPhone (UIDeviceFamily, Xcode's TARGETED_DEVICE_FAMILY: 1 iPhone, 2 iPad; none
    given is an iPhone app). harmonify migrates phone apps: an iPad-only one has no Simulator here."""
    raw = info.get("UIDeviceFamily")
    return not isinstance(raw, list) or not raw or any(str(v) == "1" for v in raw)


def _started(x: xcode.Xcode, runtime: xcode.Runtime, model: str, state) -> str:  # type: ignore[no-untyped-def]
    """A new Simulator of `model` on `runtime`, booted and taking a screenshot; its UDID. One that fails is deleted
    before the error (simctl's reason) is raised."""
    state.simulator = f"{model}, {runtime.name}"
    udid = simulator.create(x, runtime, model)
    try:
        simulator.boot(x, udid)
        with tempfile.TemporaryDirectory() as folder:
            if why := simulator.screenshot(x, udid, Path(folder) / "check.png"):
                raise config.ConfigError(f"it started but took no screenshot: {why}")
    except BaseException:
        with contextlib.suppress(config.ConfigError, OSError, subprocess.SubprocessError):  # end() tries it again
            simulator.delete(x, udid)
        raise
    return udid


def _xcode() -> xcode.Xcode:
    if (x := xcode.installed()) is None:  # removed since the start's check
        raise config.ConfigError("Xcode isn't installed")
    return x


def start(run, m: Migration, state) -> Device:  # type: ignore[no-untyped-def]
    """The original running in a new Simulator with WebDriverAgent, or on the customer's iPhone when the migration
    started for one; the live screen's original step says each part. ConfigError (or OSError) naming
    what failed."""
    if ios_kind(layout.open(m.folder)[1]) == "iphone":
        return _start_iphone(run, m, state)
    x = _xcode()
    app = m.records / ORIGINAL_APP
    info, bundle = _info(app), bundle_id(m)
    if not app.is_dir() or not bundle:
        raise config.ConfigError("step 3 kept no iOS app to run")
    target = str(info.get("MinimumOSVersion") or "")
    if not _iphone(info):
        raise config.ConfigError.keyed("ios_run.not_iphone")
    simulator.sweep(x)
    if (found := xcode.runtimes(x)) is None:  # simctl didn't answer: never "add a newer one"
        raise config.ConfigError.keyed("simulator.unknown", version=x.version)
    if not (ranked := xcode.choices(found, tuple(int(v) for v in target.split(".") if v.isdigit()))):
        raise config.ConfigError.keyed("ios_run.no_runtime", version=target)
    state.begin("original")
    state.xcode = x.version
    state.activity.set("ios_simulator")
    udid = choice.first_started(ranked, lambda c: _started(x, *c, state), lambda c: f"{c[1]}, {c[0].name}")
    simulator.install(x, udid, app, timeout=INSTALL_SECONDS)
    if not wda.built(x):
        state.activity.set("ios_wda")
    port = wda.start(run, x, udid, m.logs / LOG)
    records.append(m, "original-app", installed=True, device=udid, why="", clean=True, simulator=True)  # a Simulator of its own
    state.end("original")
    return Device(udid, port, bundle, " ".join(simulator.display(udid)))


def again(run, m: Migration, d: Device) -> None:  # type: ignore[no-untyped-def]
    """Before a round: WebDriverAgent started again in the run's Simulator (its new port in `d`), whether it answers
    or not, but for the one start() just started for the first round when it answers: one running for rounds runs
    out of file descriptors. The old runner ends first (wda.ended). Under RESTART: never beside a round's
    wda-restart that outlived it."""
    with RESTART:
        if d.fresh and wda.alive(d.port, d.udid):
            d.fresh = False
            return
        x, d.fresh = _xcode(), False
        for last in (False, True):  # once more: a start that fails now would end the run (agent_loop)
            wda.stop(run)
            if d.kind == "simulator":
                with contextlib.suppress(config.ConfigError):  # its old port still held (another program's): ours is new
                    wda.ended(x, d.udid, d.port)
            try:
                d.port = _wda(run, x, m, d, 0)
                return
            except config.ConfigError:
                if last:
                    raise


def restart(run, m: Migration, d: Device) -> bool:  # type: ignore[no-untyped-def]
    """WebDriverAgent started again within a round (the `wda-restart` request) on the port the round's values name,
    which its commands read, unless it answers again (another command's request, or the next round's again(), just
    did it): whether it was. Under RESTART. ConfigError when it doesn't start."""
    with RESTART:
        if wda.alive(d.port, d.udid):
            return False
        x = _xcode()
        wda.stop(run)
        if d.kind == "simulator":
            wda.ended(x, d.udid, d.port)  # its port free, so the new one binds it and no old one answers for it
        _wda(run, x, m, d, d.port)
        return True


def _wda(run, x: xcode.Xcode, m: Migration, d: Device, port: int) -> int:  # type: ignore[no-untyped-def]
    """WebDriverAgent started for `d`; on the iPhone its runner signed first (the profile kept may have changed)."""
    if d.kind != "iphone":
        return wda.start(run, x, d.udid, m.logs / LOG, port=port)
    from harmonify.ios import signing

    team, runner = str(iphone.saved().get("team", "")), d.wda + ".xctrunner"
    wda.build(run, x, m.logs / "wda-build.log", d.wda)
    signing.sign(wda.runner_app(x, d.wda), signing.profile(team, runner, {}, d.udid), runner, {})
    return wda.start(run, x, d.udid, m.logs / LOG, port=port, bundle=d.wda)


def _entitlements(m: Migration, team: str, bundle: str) -> tuple[dict, dict[str, str]]:
    """What the original asks for (the build's), as the team can sign it, and its App Groups renamed."""
    from harmonify.ios import signing

    try:
        asked = plistlib.loads((m.records / ENTITLEMENTS).read_bytes())
    except (OSError, ValueError):
        asked = {}
    groups = signing.renamed_groups(asked.get(signing.GROUPS, []), bundle)
    return signing.for_team(asked, team, groups), groups


def _copy(root: Path, app: Path, name: str) -> Path:
    """`app` copied to `root`/iphone/<name> (a migration's records/), an earlier copy replaced."""
    files.make_beneath(root, SIGNED)
    files.remove_tree(root, f"{SIGNED}/{name}")
    shutil.copytree(app, root / SIGNED / name, symlinks=True)
    return root / SIGNED / name


def _launch(udid: str, bundle: str, *args: str) -> None:
    code, out = iphone.devicectl(udid, "process", "launch", "--terminate-existing", bundle, *args)
    if code != 0:
        raise config.ConfigError.keyed("ios_run.iphone_failed", reason=out.strip()[-300:])


def _install(udid: str, app: Path) -> None:
    code, out = iphone.devicectl(udid, "install", "app", str(app))
    if code != 0:
        raise config.ConfigError.keyed("ios_run.iphone_failed", reason=out.strip()[-300:])


def _wipe(root: Path, udid: str, team: str, bundle: str, ents: dict) -> None:
    """`bundle`'s keychain items cleared: harmonify's stub signed as it (same team, bundle ID and keychain groups)
    installed over it and run once; the app itself is deleted after."""
    from harmonify.ios import signing

    wiper = _copy(root, signing.stub_app(), "Wiper.app")
    signing.prepare(wiper, bundle, {})
    signing.sign(wiper, signing.profile(team, bundle, ents, udid), bundle, ents)
    _install(udid, wiper)
    code, out = iphone.devicectl(udid, "process", "launch", "--terminate-existing", "--console", bundle,
                                 "-wipeKeychain")  # --console: back once the stub has cleared them and quit
    if "harmonify-wipe: cleared" not in out:
        raise config.ConfigError.keyed("ios_run.iphone_failed", reason=out.strip()[-300:] or f"exit code {code}")


def _sweep(root: Path, udid: str, team: str) -> list[str]:
    """Under the phone's lock: what a killed run left (harmonify's bundle prefix, never its own small app) deleted,
    an original's keychain items cleared first; one whose clear fails stays for the next start to try again, as
    deleting it would leave its items where nothing reaches them. The bundle IDs deleted."""
    from harmonify.ios import signing

    runner = signing.bundle_id(team, "wda") + ".xctrunner"
    gone = []
    for bundle, _ in iphone.apps(udid):
        if not bundle.startswith(f"dev.harmonify.{team.lower()}.") or bundle == signing.bundle_id(team, "anchor"):
            continue
        if bundle != runner:
            try:
                _wipe(root, udid, team, bundle, {})
            except (config.ConfigError, OSError, subprocess.SubprocessError):
                continue
        iphone.devicectl(udid, "uninstall", "app", bundle)
        gone.append(bundle)
    return gone


def forget_iphone() -> str:
    """The iPhone given up (back to the Simulator, or harmonify uninstalled): a killed run's leftovers swept, the
    phone's appearance set back and harmonify's small app removed, each tried, then the phone forgotten. Its name
    when the small app couldn't be removed (the phone away or held by a run), else ""."""
    from harmonify.ios import signing

    if not (found := iphone.saved()):
        return ""
    udid, team, name = str(found["udid"]), str(found["team"]), str(found.get("name", ""))
    code = 1
    if (held := iphone.lock(udid)) is not None:
        try:
            with tempfile.TemporaryDirectory() as tmp, contextlib.suppress(OSError, subprocess.SubprocessError):
                _sweep(Path(tmp), udid, team)
            iphone.set_back_appearance(udid)
            code = iphone.devicectl(udid, "uninstall", "app", signing.bundle_id(team, "anchor"))[0]
        finally:
            iphone.release(held)
    iphone.save(None)
    return name if code != 0 else ""


def sweep_iphone(m: Migration) -> list[str]:
    """A run's start on the iPhone, even one that installs nothing (only the finish left): a killed run's original
    cleared and deleted, while no other live run holds the phone. The bundle IDs."""
    if not (found := iphone.saved()) or (held := iphone.lock(str(found["udid"]))) is None:
        return []
    try:
        return _sweep(m.records, str(found["udid"]), str(found["team"]))
    finally:
        iphone.release(held)


def _start_iphone(run, m: Migration, state) -> Device:  # type: ignore[no-untyped-def]
    from harmonify.ios import signing

    if not (found := iphone.saved()):
        raise config.ConfigError.keyed("ios_run.no_iphone")
    udid, team, name = str(found["udid"]), str(found["team"]), str(found.get("name", ""))
    app = m.records / ORIGINAL_APP
    if not app.is_dir() or not (original := bundle_id(m)):
        raise config.ConfigError("step 3 kept no iOS app to run")
    if not any(p.udid == udid for p in iphone.phones(_xcode().developer) or []):
        raise config.ConfigError.keyed("ios_run.iphone_away", name=name)
    if (held := iphone.lock(udid)) is None:
        raise config.ConfigError.keyed("ios_run.iphone_busy", name=name)
    on_phone, bundle = False, signing.bundle_id(team, "original", original)
    try:
        state.begin("original")
        _sweep(m.records, udid, team)
        iphone.set_back_appearance(udid)  # a killed run's src-setting night
        ours = {signing.bundle_id(team, "anchor"), signing.bundle_id(team, "wda") + ".xctrunner", bundle}
        others = [n or b for b, n in iphone.apps(udid) if b not in ours]
        if found.get("free", True) and len(others) + len(ours) > SLOTS:
            raise config.ConfigError.keyed("ios_run.no_slot", name=name, apps=", ".join(others))
        anchor = signing.bundle_id(team, "anchor")
        if not signing.kept(anchor, udid):  # a free team's profile ends after 7 days: the phone would stop trusting
            _install(udid, signing.anchor(team, udid))
        ents, groups = _entitlements(m, team, bundle)
        signed_app = _copy(m.records, app, app.name)
        removed = signing.prepare(signed_app, bundle, groups)
        s = signing.sign(signed_app, signing.profile(team, bundle, ents, udid), bundle, ents)
        on_phone = True
        _install(udid, signed_app)
        _launch(udid, bundle)
        d = Device(udid, 0, bundle, kind="iphone", wda=signing.bundle_id(team, "wda"))
        x = _xcode()
        if not wda.built(x, d.wda):
            state.activity.set("ios_wda")
        d.port = _wda(run, x, m, d, 0)
        records.append(m, "original-app", installed=True, device=udid, why="", clean=False, iphone=True,
                       bundle=bundle, dropped=s.dropped, extensions=removed)
        state.end("original")
    except BaseException:
        if on_phone:  # the run ends here: nothing of it stays on the customer's phone, as at a run's end
            with contextlib.suppress(Exception):
                _clear(m, udid, team, bundle, signing.bundle_id(team, "wda"))
        iphone.release(held)
        raise
    _held[udid] = held
    return d


def fresh_iphone(m: Migration, d: Device) -> str:
    """src-fresh on the iPhone (the relay's request: harmonify signs, never the agent): the keychain items cleared
    (deleting the app keeps them), the app deleted with its data, the run's signed copy installed again and started.
    ConfigError when a step fails."""
    from harmonify.android.build import ORIGINAL_APP

    team = str(iphone.saved().get("team", ""))
    _wipe(m.records, d.udid, team, d.bundle, _entitlements(m, team, d.bundle)[0])
    if (code := iphone.devicectl(d.udid, "uninstall", "app", d.bundle))[0] != 0:
        raise config.ConfigError.keyed("ios_run.iphone_failed", reason=code[1].strip()[-300:])
    _install(d.udid, m.records / SIGNED / ORIGINAL_APP)
    _launch(d.udid, d.bundle)
    return ("harmonify installed the original app again without its data or keychain items (the test account's login "
            "too) and started it (a first start)")


def _clear(m: Migration, udid: str, team: str, bundle: str, wda_bundle: str) -> tuple[BaseException | None, bool, bool]:
    """The original's keychain items cleared, the original and WebDriverAgent deleted, each tried: the first failure,
    whether the items were cleared, whether the original was deleted. An original whose clear failed stays for the
    next start's sweep: deleted, its items would stay where nothing reaches them."""
    failed: BaseException | None = None
    try:
        _wipe(m.records, udid, team, bundle, _entitlements(m, team, bundle)[0])
    except (config.ConfigError, OSError, subprocess.SubprocessError) as e:
        failed = e
    wiped, removed = failed is None, False
    for app in (bundle, wda_bundle + ".xctrunner") if failed is None else (wda_bundle + ".xctrunner",):
        code, out = iphone.devicectl(udid, "uninstall", "app", app)
        removed = removed or (app == bundle and code == 0)
        failed = failed or (config.ConfigError.keyed("ios_run.iphone_failed", reason=out.strip()[-300:])
                            if code != 0 else None)
    return failed, wiped, removed


def end_iphone(m: Migration, d: Device) -> None:
    """The run's end on the iPhone: the original's keychain items cleared, the original and WebDriverAgent deleted,
    the phone's lock let go. Each tried; the first failure raised after."""
    failed, wiped, removed = _clear(m, d.udid, str(iphone.saved().get("team", "")), d.bundle, d.wda)
    # the report and the end screen say whether it's clear
    records.append(m, "original-removed", wiped=wiped, removed=removed, device=d.udid, bundle=d.bundle)
    with contextlib.suppress(OSError):  # its signed copies: made again at a continue
        files.remove_tree(m.records, SIGNED)
    iphone.set_back_appearance(d.udid)  # src-setting night's; else at the next start
    if (held := _held.pop(d.udid, None)) is not None:
        iphone.release(held)
    if failed is not None:
        raise failed
