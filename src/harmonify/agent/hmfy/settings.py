"""Paths, serials and lock files. Machine paths come from harmonify's config.json (or its finder) when a command needs
them, never at import; the phone serial and the source device come from the round's values file."""

from __future__ import annotations

import functools
import os
import subprocess
from pathlib import Path

from harmonify import config
from harmonify.devices import servers
from harmonify.system import host


# Where the ORIGINAL Android app runs: "emulator" (this tool's own headless emulator, the default)
# or the adb serial of a real phone. The round's values file holds the migration's (harmonify.migration.agent_loop).
SRC_DEVICE = os.environ.get("HARMONIFY_SOURCE_DEVICE") or "emulator"
# the original's platform (the round's values): "ios" replaces the src-* commands with hmfy/ios.py's
IOS = os.environ.get("HARMONIFY_SOURCE_PLATFORM") == "ios"
IPHONE = os.environ.get("HARMONIFY_IOS_DEVICE") == "iphone"  # the original on the customer's own iPhone
WDA_PORT = os.environ.get("HARMONIFY_WDA_PORT", "")  # the run's WebDriverAgent (iOS); "" without one
# its Simulator's screenshot argument ("--display=primary" or ""), asked once per run; None outside a round
SIMULATOR_DISPLAY = os.environ.get("HARMONIFY_SIMULATOR_DISPLAY")
EMULATOR = SRC_DEVICE == "emulator"
AVD = "harmonify-source"
SRC_SERIAL = "" if EMULATOR else SRC_DEVICE  # the emulator's: the run's relay names it, its port changes
EMULATOR_DOWN = "the Android emulator isn't running"  # the relay's `source-device` answer while it isn't booted
# the relay's `source-device` answer when the run has no Android device (the original app can't run anywhere)
NO_SOURCE = "this migration has no Android device: compare with the source code"
# what a src- command's refusal and a refused block say in a run without the original app
CHECK_SOURCE = "check the row on the HarmonyOS phone against the source code"
BUNDLE = os.environ.get("HARMONIFY_BUNDLE", "")  # the profile's, from the round's values
# the original app's package, from the round's values: "" unless harmonify installed it on this source device this run
SOURCE_PACKAGE = os.environ.get("HARMONIFY_SOURCE_PACKAGE", "")
RELAY = os.environ.pop("HARMONIFY_RELAY", "")  # "<port> <token>"; popped: no child the tool starts gets it
# "<folder> <token>": a sandboxed AI tool's request channel (files), instead of RELAY; popped likewise
MAILBOX = os.environ.pop("HARMONIFY_MAILBOX", "")
# under Codex: the round's private proxy file harmonify wrote (its commands' environment holds no proxy)
PROXY_FILE = os.environ.get("HARMONIFY_PROXY_FILE", "")
FORWARDED = os.environ.get("HARMONIFY_FORWARDED") == "1"  # run by harmonify for the agent, outside the sandbox
APP = Path(os.environ.get("HARMONIFY_APP", "migrated")).resolve()
OUT = Path(os.environ.get("HARMONIFY_OUT", "screenshots")).resolve()
# the work folder (a forwarded command runs in it): every file a phone command writes goes in through
# files.open_beneath, never through a link the agent planted
WORK = Path(os.path.abspath(".")) if FORWARDED else APP.parent
DATA = APP.parent.parent  # harmonify-data: records/, features.json
SCRATCH = (WORK / ".harmonify").resolve()  # the tool's own files (layout dumps, emulator log), made on use


# hmfy's subcommands that touch a device: under a sandboxed AI tool they run in harmonify, outside the sandbox;
# src-install is harmonify's own, never the agent's
DEVICE = frozenset({"screenshot", "ui", "tap", "swipe", "type", "back", "longtap", "drag", "draghold", "open-app", "list-apps",
                    "launch", "log", "trigger-work", "src-trigger-work", "rotate", "install", "fresh", "type-account", "src-launch", "src-ui", "src-screenshot",
                    "src-tap", "src-swipe", "src-longtap", "src-drag", "src-draghold", "src-type", "src-back", "src-device",
                    "src-boot", "src-stop", "src-type-account", "src-setting", "src-settings", "src-log", "src-push", "gestures",
                    "src-gestures", "src-fresh", "put-file", "src-put-file", "get-file", "src-get-file",
                    "mkdir", "src-mkdir", "rm-file", "src-rm-file",
                    "rm-folder", "src-rm-folder", "stop-app", "src-stop-app", "key", "src-key", "fingers", "start", "src-start",
                    "open-uri", "src-open-uri"})
# hmfy's subcommands that write harmonify's records (features.json, records/): under a sandboxed AI tool they run in
# harmonify too, so the agent's box never writes the records
RECORDS = frozenset({"verdict", "feature", "features", "resource", "resources"})
MAX_ARGS = 64  # a forwarded command's arguments, at most


def sh(argv: list[str], timeout: float = 120, *, hold: int | None = None, **kw) -> subprocess.CompletedProcess[str]:
    """`argv`'s output as UTF-8. `hold`: a build command, and the build lock's descriptor. POSIX hands it down, so
    hvigor keeps the lock if hmfy is killed alone. Windows runs the command in its own job instead, which ends with
    hmfy: a killed hmfy leaves no build behind to need the lock. hdc and adb run in no job: one may start the shared
    server, which must outlive the command."""
    if os.name != "nt":
        return subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
                              **kw, **({"pass_fds": (hold,)} if hold is not None else {}))
    from harmonify.system import jobs, win32

    try:
        if hold is not None:
            return jobs.run(argv, timeout, **kw)
        return subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, **kw)
    except OSError as e:
        if (blocked := win32.sac_error(e, argv[0])) is None:
            raise
        raise blocked from e


def sdk_ets() -> list[Path]:
    # The round already resolved this path outside the sandbox. Rechecking it through config would discover
    # ProgramData and inspect its private root on Windows, which local, read-only commands cannot access.
    if os.environ.get("HARMONIFY_AGENT"):
        if not (pinned := os.environ.get("HARMONIFY_SDK_HOME")):
            return []  # no SDK in this round: source/migrated remain readable, never discover host settings
        tools = Path(pinned)
    else:
        tools = config.harmonyos_tools_dir()
    sdk = tools / "sdk/default"
    return [sdk / "openharmony/ets", sdk / "hms/ets"]


def hdc_cmd() -> list[str]:
    """hdc and its global options, looked up per call (a server may start meanwhile). Our server running: its program
    with `-p`, which skips hdc's own server query (1.4 s a call where hdc's pid file is stale, 0.05 s with it). No
    server: the user's own hdc without `-p`, which would only print "Connect server failed" instead of starting one."""
    port = servers.hdc_port()
    found = servers.server_program(port, "hdc")
    if isinstance(found, servers.Ours):
        return [str(found.path), "-p"]
    from harmonify.toolchain import paths  # not at import: hmfy stays light

    return [str(servers.program("hdc", paths.hdc(config.harmonyos_tools_dir()), port))]


def _adb_found() -> Path | None:
    """The user's adb (their Android SDK's), else harmonify's own once installed."""
    from harmonify.toolchain import android_sdk, paths  # not at import: hmfy stays light

    # macOS: never one built for Intel Macs only (an old SDK's) on a Mac without Rosetta
    if (sdk := android_sdk.user_sdk()) is not None and (user := paths.adb(sdk)).is_file() and not host.intel_only(user):
        return user
    own = android_sdk.own_sdk()
    return paths.adb(own) if android_sdk.has(own, android_sdk.PACKAGE_ADB) else None


def adb_path(start: bool = True) -> Path:
    """The running adb server's program, else the user's adb, else harmonify's own (servers.adb_env gives the
    environment every process of it gets). No server running (it died): started first the shared way
    (servers.start_servers), since any adb command starts one itself, inside that command's unit or job, which ends
    it with the command. `start=False`: start_servers' own lookup."""
    port = servers.adb_port()
    found = servers.server_program(port, "adb")
    if isinstance(found, servers.Ours):
        return found.path
    if start and isinstance(found, servers.Free) and _adb_found() is not None:
        import logging

        servers.start_servers(logging.getLogger("harmonify.servers").info, "adb")
    return servers.program("adb", _adb_found(), port)


def adb_missing() -> bool:
    """No adb server runs and the computer has no adb: harmonify downloads its own."""
    return isinstance(servers.server_program(servers.adb_port(), "adb"), servers.Free) and _adb_found() is None


@functools.cache  # per process: one phone per command (cleared between tests)
def hm_serial() -> str:
    """HARMONIFY_SERIAL (the round's: the phone harmonify matched), else the one connected phone (a tool run
    outside harmonify)."""
    s = os.environ.get("HARMONIFY_SERIAL")
    if not s:
        try:
            out = sh([*hdc_cmd(), "list", "targets"], timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired) as e:
            raise config.ConfigError(f"couldn't list the connected HarmonyOS phones: {e}") from None
        targets = [t for t in (l.strip() for l in out.splitlines()) if t and t != "[Empty]"]
        if len(targets) != 1:
            raise config.ConfigError(f"{len(targets)} HarmonyOS phones connected: connect one HarmonyOS phone")
        s = targets[0]
    return config.check_serial(s)


def hm_lock(serial: str = "") -> Path:
    """The lock file of `serial`'s HarmonyOS phone (default: this command's phone)."""
    return config.lock_file(config.lock_name("hmos-phone", config.check_serial(serial) if serial else hm_serial()))


def src_lock(device: str = SRC_DEVICE) -> Path:
    """The source device's lock; `device` "emulator" or an adb serial (harmonify's relay passes the run's)."""
    return config.lock_file("android-emulator-harmonify.lock" if device == "emulator"
                            else config.lock_name("android-phone", config.check_serial(device)))


def boot_lock() -> Path:
    return config.lock_file("android-emulator-harmonify-boot.lock")
