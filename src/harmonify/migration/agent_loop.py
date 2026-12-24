"""Run the AI tool's sessions toward GOAL.md until JOURNAL.md says DONE: `run()`, started by `harmonify migrate`.

Each session is fresh; JOURNAL.md carries the state between them. Records stay outside the agent's reach in
harmonify-data/records. Every session and the emulator run in harmonify's own units, so Ctrl+C, a closed window or
a kill ends them all.
"""

from __future__ import annotations

import contextlib
import errno
import importlib.metadata
import itertools
import json
import math
import os
import platform
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from harmonify import config, masking, messages, signing, system, terminal
from harmonify.ai import backend as ai
from harmonify.ai import session_log
from harmonify.ai.backend import KEY_KINDS, Backend, Ended, Kind, Stderr, Tokens
from harmonify.android import apk as apk_file
from harmonify.agent.hmfy import guards, verdicts
from harmonify.agent.hmfy.settings import hm_lock, hm_serial, src_lock
from harmonify.devices import emulator, matching, phone_state, put_records, simulator, wda
from harmonify.devices.servers import start_servers
from harmonify.messages import t
from harmonify.devices.matching import Device
from harmonify.migration import (attention, endings, features, finish, fix, hap_install, inspection, installs,
                                 language, layout, log, own_project, pause, records, source_platform, translation)
from harmonify.migration.activity import Activity, State
from harmonify.migration.app_identity import template_values_left
from harmonify.migration import interactive, talk
from harmonify.migration.interactive import Steps
from harmonify.migration.inventory import Inventory
from harmonify.migration.layout import Migration
from harmonify.migration.phones import Phones, add_signer, mark_device
from harmonify.migration.relay import Mailbox, Relay, forwarder
from harmonify.migration.secrets import Account, test_accounts
from harmonify.migration.stall import StallCheck
from harmonify.migration.stream import StreamLog
from harmonify.system import disk, files, git, host, network
from harmonify.system.box import denials
from harmonify.system import env as system_env
from harmonify.system.processes import Run, _say, emulator_ports
from harmonify.toolchain import baseline, huawei, xcode

PKG = Path(__file__).resolve().parents[1]
SESSION_SECONDS = 4 * 3600  # the hang guard: the round is ended and a new one starts
WAIT_STEP = 1  # seconds: the session is waited for in steps this long, the device poll between them
DISK_EVERY = 60  # wait steps between two free-space checks during a round
RESET_MARGIN = 60  # seconds after a usage limit's reset before the next round; also the wait for a reset already past
NO_RESET = 600  # the wait for a usage limit without a usable reset time
NETWORK_GAPS = (30, 60, 120, 300)  # the first network wait's checks; a round starts at the 5-minute one anyway
HM_BUILD_WAIT = 1200  # seconds one `hmfy build` from the box waits for its build, under the tool's 25-minute wait
INSTALL_SECONDS = 1500  # src-install's two uninstalls (120 s) and two installs (600 s: a 4 GB APK over USB 2)
ORIGINAL_APK = "original-app.apk"  # in records/: the original app, installed before a run's first round
ORIGINAL_PARTS = "original-app-parts"  # in records/: a split set's parts, installed with its base APK (ORIGINAL_APK)
APK_TMP = "original-app-tmp-"
# adb's install codes whose cause is in the APK on this kind of device: recorded, never tried again
APK_SIDE = {"INSTALL_FAILED_NO_MATCHING_ABIS": "abi", "INSTALL_FAILED_OLDER_SDK": "sdk",
            "INSTALL_FAILED_INVALID_APK": "bad", "INSTALL_FAILED_TEST_ONLY": "bad"}
# the install failures a real Android phone can't get past this run: the app-side ones, the device lacking what the
# app needs (matching.blockers, checked before the install) and another app's signature
CANT_RUN = (*APK_SIDE.values(), "needs", "other_signature")
# refusals that end the run `codex-check` with their own text, so `list` shows the customer must act: the AI tool's
# checks, a missing agent tool, or a sandbox the AI's commands can't run in
CODEX_CHECK = ("ai.codex_needs_unsandboxed", "ai.codex_sandbox_failed", "ai.codex_unrecognized",
               "ai.codex_store_ephemeral", "ai.codex_provider", "ai.codex_provider_env", "ai.codex_config_unreadable",
               "ai.codex_managed_unreadable",
               "ai.login_unrecognized", "ai.login_changed", "ai.claude_login_in_settings", "agent.tool_missing",
               "box.unavailable", "box.leaked", "box.commands_failed", "config.claude_char", "ai.claude_box_check",
               "box.stopped_copy", "box.stopped")
QUOTE = 200  # the most of the AI tool's own words a codex-check text quotes


def account_ending(ending: str, backend: Backend, login: str) -> str:
    """An ending as the run ends on it: with an API key a refused login is the key, a plan's limit its credit;
    a ChatGPT plan's credits, cap or quota are the plan's limit."""
    if login in KEY_KINDS:
        return {"logged-out": "key-refused", "plan-limit": "credit"}.get(ending, ending)
    return "plan-limit" if backend.name == "gpt" and ending == "credit" else ending


def check_text(e: config.ConfigError) -> str:
    """A refusal of the checks before a round (CODEX_CHECK) as the codex-check ending's text; any other raised again."""
    if e.key not in CODEX_CHECK:
        raise e
    return t(e.key, **{k: masking.active().text(str(v))[:QUOTE] for k, v in e.params.items()})


END_TEXT = 300


def ending_text(reason: str, text: str) -> str:
    """The AI tool's own words cut at END_TEXT; a codex-check text whole, as its quoted words are cut already and its
    guidance comes last."""
    return text if reason == "codex-check" else text[:END_TEXT]


SIGHUP = getattr(signal, "SIGHUP", None)  # POSIX: Windows imports the loop too
SIGBREAK = getattr(signal, "SIGBREAK", None)  # Windows: Ctrl+Break, a signal whatever the console's mode
SIGNALS = tuple(s for s in (signal.SIGINT, signal.SIGTERM, SIGHUP, SIGBREAK) if s is not None)
LOG, EMULATOR, SERVERS = log.logger("loop"), log.logger("emulator"), log.logger("servers")


class Stopped(BaseException):
    """A stop signal: the run ends in order. Not a SystemExit, since what catches a lock's BUSY catches those.
    `reason`: "stopped" (SIGINT, SIGBREAK) or "interrupted" (SIGTERM, SIGHUP: a closed window, a logout)."""

    def __init__(self, reason: str, signal_name: str = ""):
        super().__init__(reason, signal_name)
        self.reason, self.signal_name = reason, signal_name

    def __str__(self) -> str:
        return f"{self.signal_name} ({self.reason})" if self.signal_name else self.reason


def _ignore(signum: int, frame: object) -> None:
    """Does nothing. Never SIG_IGN instead: that survives exec, so every later child would ignore the signal."""


def _handle(handler: Callable[[int, object], None]) -> None:
    """Sets `handler` for SIGNALS, except a SIGHUP already ignored (started with nohup)."""
    for s in SIGNALS:
        if not (s == SIGHUP and signal.getsignal(s) == signal.SIG_IGN):
            signal.signal(s, handler)


def _quiet() -> None:
    _handle(_ignore)


def _stop_on_signal(signum: int, frame: object) -> None:
    _quiet()  # once: a later signal (a closing window can send SIGHUP twice) can't cut the stop short
    raise Stopped("stopped" if signum in (signal.SIGINT, SIGBREAK) else "interrupted", signal.Signals(signum).name)


# only with tools that have it (API 26.0.0): older tools can't compile it
GLASS = """
- Glass: {glass_where}, give its HarmonyOS stock component ArkUI's own material: `systemMaterial`
  (`uiMaterial.ImmersiveMaterial` from `@kit.ArkUI`); a floating tab bar is `Tabs` with `.barOverlap(true)` and
  `.barFloatingStyle({ systemMaterial: … })`. It is API 26.0.0{glass_guard}. Never a UI Design Kit (`Hds…`) component for it, and no glass where the original has none."""


def goal_text(platform: str | None = None, mn: int = guards.MIN_API, original: bool = True) -> bytes:
    """GOAL.md for an app from `platform` (None: Android). `mn`: the lowest API the app keeps. `original` False: the
    run has no original app, so the goal says to check against the source code."""
    sdk = config.harmonyos_tools_dir() / "sdk/default"
    try:
        shown = "~/" + sdk.relative_to(Path.home()).as_posix()
    except ValueError:
        shown = sdk.as_posix()
    api = huawei.sdk_api(config.harmonyos_tools_dir())
    if api == mn:
        line = (f"The SDK in these tools is API {mn} too: functions newer than API {mn} don't exist in these tools and "
                f"won't compile, so use API {mn} functions only and write no `deviceInfo.sdkApiVersion` checks for newer ones.")
    else:
        line = (f"The SDK is newer{f' (API {api})' if api else ''}: use a newer function only inside an inline "
                "`if (deviceInfo.sdkApiVersion >= N) { … } else { … }`; `hmfy build` fails on any other use and says how to fix it.")
        if api and api >= 26:
            line += (" A function from API 26.0.0 on takes a second check inside that if: "
                     "`if (deviceInfo.apiAvailable('26.0.0')) { … } else { … }`.")
    guard = ": guarded as above, with the plain component in each else" if mn < 26 else ""  # nothing to guard from 26
    glass = GLASS.replace("{glass_guard}", guard) if api and api >= 26 else ""
    text = (PKG / "agent/goal.md").read_text(encoding="utf-8").replace("{glass}", glass)
    goal = source_platform.fill(text, platform, original).encode("utf-8")
    return (goal.replace(b"{tools_api_line}", line.encode()).replace(b"{min_api}", str(mn).encode())
            .replace(b"{harmonyos_sdk}", shown.encode()))


def account_goal(m: Migration) -> bytes:
    """GOAL.md's part for the test accounts the user gave: one, with what it's for and its server's part, or the
    numbered list of several, each with what it's for and its server; b"" without one."""
    given = test_accounts(ai.record(m))
    if len(given) == 1:
        a = given[0]
        part = (PKG / "agent/goal-account.md").read_text(encoding="utf-8") \
            .replace("{label}", f', for "{a["label"]}"' if a["label"] else "") \
            .replace("{to_it}", " to it" if a["label"] else "")  # a labelled one: never another service's sign-in
        if a["server"]:
            part += (PKG / "agent/goal-server.md").read_text(encoding="utf-8").replace("{server}", a["server"])
        return part.encode("utf-8")
    if not given:
        return b""
    lines = [f"{n}. " + (f'"{a["label"]}"' if a["label"] else "(no use given)")
             + (f", server `{a['server']}`" if a["server"] else "") for n, a in enumerate(given, 1)]
    servers = ("\nWhere an app asks which server to sign in to, type that account's server yourself (`hmfy type`, "
               "`hmfy src-type`); sign in to no other server.") if any(a["server"] for a in given) else ""
    return (PKG / "agent/goal-accounts.md").read_text(encoding="utf-8").replace("{n}", str(len(given))) \
        .replace("{accounts}", "\n".join(lines)).replace("{servers}", servers).encode("utf-8")


def goal_file(m: Migration, platform: str | None, ios_device: str = "", original: bool = True) -> bytes:
    """GOAL.md: the goal plus the parts for an iPhone original, the test accounts, the customer's own HarmonyOS
    project and the build fix, each only when it applies."""
    iphone = (PKG / "agent/goal-iphone.md").read_bytes() if ios_device == "iphone" else b""
    level = baseline.read(m.data).min_api or guards.MIN_API
    return goal_text(platform, level, original) + iphone + account_goal(m) + own_project.goal(m) + fix.goal(m) \
        + language.goal(m).encode("utf-8")


def write_agent_files(work: Path, relay: tuple[int, str, str] | None = None, serial: str | None = None, *,
                      source_device: str, data: Path | None = None, mailbox: Path | None = None,
                      proxy_file: Path | None = None, source_package: str = "",
                      platform: str | None = None, wda_port: int | None = None,
                      simulator_display: str = "", ios_device: str = "", original: bool = True) -> dict[str, str]:
    """Copy GOAL.md into `work` and write the round's values for `hmfy` into its private file (mode 600), replacing
    whatever is there, a link included. The relay's token is only in that file. `mailbox`: a sandboxed AI tool's
    request folder, named instead of the relay's port, which its commands can't reach. Java, the HarmonyOS tools and
    the settings folder go in resolved, since the tool's environment drops the user's JAVA_HOME and the like. Every
    value is always written, so one the agent sets in its environment never wins. Returns the values."""
    platform = platform or source_platform.recorded(Migration(work.parent.parent)) or "android"
    # the work folder's own folders absolute: `hmfy` runs from any folder (`cd migrated && hmfy build`)
    values = {"HARMONIFY_SOURCE_DEVICE": source_device, "HARMONIFY_APP": str(work / "migrated"),
              "HARMONIFY_OUT": str(work / "screenshots"), "HARMONIFY_SOURCE_PACKAGE": source_package,
              "HARMONIFY_SOURCE_PLATFORM": platform, "HARMONIFY_WDA_PORT": str(wda_port or ""),
              "HARMONIFY_SIMULATOR_DISPLAY": simulator_display, "HARMONIFY_IOS_DEVICE": ios_device}
    if proxy_file is not None:
        values["HARMONIFY_PROXY_FILE"] = str(proxy_file)
    if relay:
        port, token, bundle = relay
        values |= ({"HARMONIFY_MAILBOX": f"{mailbox} {token}"} if mailbox is not None else
                   {"HARMONIFY_RELAY": f"{port} {token}"}) | {"HARMONIFY_BUNDLE": bundle}
    if serial:
        values["HARMONIFY_SERIAL"] = serial
    for var, find in (("HARMONIFY_JAVA_HOME", config.java_home), ("HARMONIFY_SDK_HOME", config.harmonyos_tools_dir),
                      ("HARMONIFY_ANDROID_SDK_HOME", config.android_sdk_dir),
                      ("HARMONIFY_CONFIG_DIR", config.config_path)):
        try:
            if (found := find()) is not None:
                values[var] = str(found)
        except config.ConfigError:  # not found: the tool's own finder says so when a command needs it
            pass
    if os.name == "nt":  # the Git root harmonify found: hmfy grep uses it as it is, never looks again. Always set
        found = git.bash()  # ("" without Git), so a value the agent sets itself never wins
        values[git.GIT_DIR] = str(found.parent.parent) if found else ""
    # a temp file then a rename, never through a link; under a run, through the pinned harmonify-data/
    files.replace_beneath(work, "GOAL.md", goal_file(Migration(work.parent.parent), platform, ios_device, original), 0o644)
    write_values(data if data is not None else work.parent, "migrate", values)
    for old in ("hmy", "hm", "hmfy", "hmfy.ps1"):  # leftover launchers: a file or a link (a dangling one too)
        files.unlink_beneath(work, old)
    return values


def write_values(data: Path, kind: Kind, values: dict[str, str]) -> None:
    """The round's values under trusted Migration.data, with harmonify's pinned environment values."""
    rel = system_env.agent_file(data, kind).relative_to(data)
    files.make_beneath(data, rel.parent)
    files.replace_beneath(data, rel, json.dumps(system_env.pinned() | values).encode(), 0o600)


@contextlib.contextmanager
def migration_lock(m: Migration) -> Iterator[None]:
    """15 s: a report rebuild or a status probe may hold the run lock a moment."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(layout.take_run_lock(m, "migration run", wait=15))
        except SystemExit as e:
            if isinstance(e, config.ConfigError):  # keyed: the settings folder, or the migration deleted while waiting
                raise
            held = m.run_lock.read_text(encoding="utf-8", errors="replace").strip()
            sys.exit(f"this migration is already running ({held}); if it isn't, try again")
        yield


def _emulator_start(run: Run, stop: threading.Event, run_tag: str | None) -> tuple[bool, str]:
    """The relay's `emulator` request. The run-start mark is written beside the reply, never holding it up: an hmfy
    command waiting for this boot may hold the emulator's lock."""
    try:
        serial = emulator.ensure(run, EMULATOR.info, stop)
        threading.Thread(target=_mark_emulator, args=(serial, run_tag), kwargs={"wait": 900, "stop": stop},
                         daemon=True).start()
    except SystemExit as e:  # the boot lock's BUSY, "stopping"
        return False, str(e.code)
    except config.ConfigError as e:
        return False, str(e)
    return True, "Android emulator ready"


def _emulator_stop(run: Run) -> tuple[bool, str]:
    """The relay's `emulator-stop` request: only the emulator this run started."""
    try:
        if emulator.stop(run):
            return True, "the Android emulator is stopped"
    except SystemExit as e:
        return False, str(e.code)
    except config.ConfigError as e:
        return False, str(e)
    if emulator_ports(True):
        return False, "the emulator belongs to another migration's run"
    return True, "the Android emulator isn't running"


def _source(record: dict[str, object]) -> str:
    """Where the original app runs; HARMONIFY_SOURCE_DEVICE wins, for checks with a stand-in device."""
    saved = record.get("source_device")
    return os.environ.get("HARMONIFY_SOURCE_DEVICE") or (saved if isinstance(saved, str) and saved else "emulator")


def run(m: Migration, record: dict[str, object], signer: signing.Signer | None, bundle: str,
        prepare: Callable[[], list[str]] | None = None, state: State | None = None,
        accounts: list[Account] | None = None, mask: masking.Mask | None = None, phones: Phones | None = None,
        backend: Backend | None = None, tool_version: str = "",
        left: finish.Pending | None = None, steps: Steps | None = None) -> tuple[str, str]:
    """One run of the migration, from its run lock to the report; returns how it ended (reason, text in the user's
    language). The caller holds the shared lock. `prepare` runs first under the run lock; its lines are the screen's
    notices. `mask` masks the log, the records, the relay's replies and the saved streams for the whole run. `left`:
    the finish the caller set up for; the run ends on an error when something else is left by the time it decides."""
    state = state or State(m)
    backend = backend or ai.of(record)
    m.sessions.mkdir(exist_ok=True)
    _handle(_stop_on_signal)  # from the run-lock wait on: a stop there ends in order too
    try:
        # harmonify-data/ pinned before any round: harmonify's writes go through this very folder, never one the
        # agent put in its place
        with migration_lock(m), files.pinning(m.data), _proxy_file_for_run(m), log.opened(m) as written, \
                masking.activate(mask or signing_mask(signer)):
            _sweep_left(m)
            unwritable = t("folders.unwritable", path=m.logs)  # under the screen, stderr goes nowhere visible
            written.watch(lambda: unwritable in state.notices or state.say(unwritable))  # any thread's log
            if prepare is not None:
                state.notices += prepare()
            # once continued here a migration needs the sandbox: marked before any box starts, so an older
            # harmonify can never continue it without one
            saved = layout.open(m.folder)[1]
            if saved["format"] < layout.OPEN_FORMAT:  # not FORMAT: that would shut every older version out
                layout.write_record(m, saved | {"format": layout.OPEN_FORMAT, "harmonify": _version()})
            try:
                model, effort = run_settings(m)  # after the reconcile, which may have replaced the model
                if backend.name == "custom":  # its backend holds its service: the reconciled record's, model included
                    backend = ai.of(saved)
                outcome = _run(m, model, signer, bundle, phones.source if phones else _source(record), state,
                               accounts, phones, backend=backend, effort=effort, tool_version=tool_version, left=left,
                               steps=steps)
            except Stopped:
                raise
            except BaseException as e:  # recorded and logged by _run; the end screen says it
                text = replaced(e) or (terminal.error_text(e) if isinstance(e, config.ConfigError) else str(e))
                outcome = ("error", text.partition("\n")[0] or type(e).__name__)
    except Stopped as e:
        outcome = (e.reason, "")
    except files.Replaced as e:  # harmonify-data/ was a link or gone at the start
        outcome = ("error", replaced(e))
    return outcome  # done only after step 8


def _sweep_left(m: Migration) -> None:
    """Removes what killed runs left (Codex state folders, the AI tools' session logs), this migration's and those
    of migrations not running. Never fails the run."""
    from harmonify.ai import codex
    from harmonify.migration import index

    try:
        folders = [e.folder for e in index.entries(save=False)]
    except (Exception, SystemExit) as e:  # an unreadable index is a ConfigError: this migration's own still swept
        LOG.warning(f"reading the migrations to sweep failed: {e!r}")
        folders = []
    try:
        codex.sweep_states(folders, own=m.folder)
    except Exception as e:
        LOG.warning(f"emptying the other migrations' Codex state folders failed: {e!r}")
    session_log.sweep(folders, ai.every(), own=m.folder)


def replaced(e: BaseException) -> str:
    """The text of a run ended because harmonify-data/ was replaced; "" for any other error."""
    return t("folders.replaced", path=e.root) if isinstance(e, files.Replaced) else ""


def _proxy_file(m: Migration) -> Path:
    from harmonify.ai.codex import proxy_file

    return proxy_file(m)


@contextlib.contextmanager
def _proxy_file_for_run(m: Migration) -> Iterator[None]:
    """The rounds' private proxy file lives only while its run does: a crashed run's is removed at the start."""
    files.unlink_beneath(m.data, _proxy_file(m).relative_to(m.data))
    try:
        yield
    finally:
        files.unlink_beneath(m.data, _proxy_file(m).relative_to(m.data))


def run_settings(m: Migration) -> tuple[str, str]:
    """The model and effort `m` records; its AI's defaults for a record made before run settings."""
    record = ai.record(m)
    run = record.get("run") if isinstance(record.get("run"), dict) else {}
    ai_name = run.get("ai") if run.get("ai") in ai.DEFAULTS else "claude"  # type: ignore[union-attr]
    model, effort = ai.DEFAULTS[ai_name]  # type: ignore[index]
    return str(run.get("model") or model), str(run.get("effort") or effort)  # type: ignore[union-attr]


def signing_mask(signer: signing.Signer | None) -> masking.Mask:
    """A mask holding the signing passwords: the start of every mask harmonify builds."""
    return add_signer(masking.Mask(), signer) if signer is not None else masking.Mask()


def _run(m: Migration, model: str, signer: signing.Signer | None, bundle: str, source: str,
         state: State | None = None, accounts: list[Account] | None = None, phones: Phones | None = None, *,
         backend: Backend | None = None, effort: str = "", tool_version: str = "",
         left: finish.Pending | None = None, steps: Steps | None = None) -> tuple[str, str]:
    """The run under its lock: its units, the relay, the sessions; one `finally` ends everything."""
    run, relay, current, state = Run(m.work), None, [], state or State(m)
    inventory: Inventory | None = None
    backend = backend or ai.of(ai.record(m))
    effort = effort or run_settings(m)[1]
    outcome = ("error", "")  # (reason, text) for run-end
    failed: finish.FinishError | None = None
    _handle(_stop_on_signal)
    LOG.info(f"run start: harmonify {_version()}, {platform.platform()}, Python "
             f"{platform.python_version()}, HarmonyOS tools {_tools_version()}")
    try:
        run.open()
        # what harmonify's boxes are refused goes into this run's records
        denials.to(lambda fields: records.append(m, "box-denials", **fields))
        if sys.platform == "win32":  # a round's box that is slow to set up (once after an update) says why
            from harmonify.system.box import windows

            windows.NOTICE = lambda line: (state.say(line), lambda: state.change_notices(
                lambda notices: [x for x in notices if x != line]))[1]
        # WDA's result bundle holds typed text, the test account's password too: a killed run's goes at every start,
        # as a continue may never start WDA
        try:
            files.remove_tree(m.logs / wda.RESULTS)
        except OSError as e:  # the run goes on: WDA's own start tries again, and refuses if it can't
            LOG.warning(f"a killed run's WebDriverAgent results couldn't be removed: {e}")
        _sweep_simulators(m)
        if left is None or left.step != "check":
            # `hdc list targets` captures its pipes, which a new server could hold open.
            start_servers(SERVERS.info, "hdc")
        # the relay and the tool use the same phone and lock file
        phones = phones or Phones(hm_serial(), source)
        phones.m, phones.state = m, state
        phones.save_answers()  # step 0's replace answers, now under the run lock
        said = backend.service.reported if backend.name == "custom" else ""  # type: ignore[attr-defined]
        LOG.info(f"model {model}, effort {effort or 'none sent'}"
                 f"{f' (the service reported {said} at setup)' if said else ''}, HarmonyOS phone {phones.hm or 'none yet'}, source device "
                 f"{phones.source or 'none yet'}")
        # a run stopped in steps 7 or 8 finishes without a round and without the Android side; with only step 8 left
        # it needs no phone and serves no agent
        now = finish.pending(m)
        runs = records.read(m)
        moved = _record_start(m, backend, model, effort, tool_version, phones.hm, phones.source)
        # the caller set up for the finish `left` alone (no AI checks, for step 8 no signing): anything else is refused,
        # after run-start, so the refusal's run-end is this run's and not the run before's
        if left is not None and now != left:
            from harmonify.cli import migrations

            # the report shows this text later in any shell: a command for each, or one POSIX command when those
            # don't fit in the record
            forms = migrations.continue_anywhere(m.folder)
            if "command" not in forms and \
                    len(messages.english("migrate.changed_at_start_shells", name=m.name, **forms)) > END_TEXT:
                forms = {"command": f"harmonify migrate {host.shell_quote(m.folder.name, 'posix')}"}
            key = "migrate.changed_at_start" if "command" in forms else "migrate.changed_at_start_shells"
            raise config.ConfigError.keyed(key, name=m.name, **forms)
        left = now
        state.heard = left is not None  # only the finish is left: no round would give the AI what is typed
        # "" when the run-start record wasn't written: a phone then gets no mark and older runs' marks are removed
        phones.run_tag = put_records.fresh_tag(runs, records.read(m))
        if not phones.run_tag:
            LOG.warning("the run-start record wasn't written: no phone gets a run-start mark this run")
        phones.mark()
        if left is None:  # a finish keeps no screen on: its install needs none
            phones.keep_awake()  # on since step 0: recorded now, under the run lock
        phones.ensure()
        if phones.sign is not None and phones.sign.signer is not None and phones.sign.choice is not None:
            signer, bundle = phones.sign.signer, phones.sign.choice.bundle
            add_signer(masking.active(), signer)
        serial = phones.hm
        if left is not None and left.step in ("step8", "check"):  # no agent: the check is a read-only session
            agent: tuple[int, str, str] = (0, "", bundle)
        else:
            relay = Relay(m, signer, bundle, log=log.logger("relay").info, serial=serial, lock_path=hm_lock(serial),  # type: ignore[arg-type]
                          emulator=lambda: _emulator_start(run, relay.stopping, phones.run_tag),  # type: ignore[union-attr]
                          emulator_stop=lambda: _emulator_stop(run), accounts=accounts,
                          source=phones.original, choice=phones.sign.choice if phones.sign is not None else None,
                          devices=phones.used, events=queue.SimpleQueue(), state=state, installed=phones.installed,
                          ios=lambda: phones.ios, wda_restart=lambda: _wda_restart(run, m, phones))
            agent = (relay.start(), relay.token, bundle)
        if relay is not None and backend.sandboxed:  # its commands reach no loopback port: device commands come as files
            relay.mailbox = Mailbox(relay, m.folder / "harmonify-data" / "relay",
                                    forwarder(lambda argv, **kw: run.start("forward", argv, **kw),
                                              lambda: relay.mailbox.env, m.work, relay.stopping))
            relay.mailbox.start()
            # `hmfy build` from the box: harmonify builds in its own build box, one build at a time
            from harmonify.agent.hmfy import build as hmfy_build
            from harmonify.migration.build_fix import BuildService

            hm = BuildService(lambda: (lambda code, text: (code == 0, text))(*hmfy_build.run(m.work / "migrated")),
                              wait=HM_BUILD_WAIT, tool="hmfy")
            relay.open_hm_build(hm.request)
        from harmonify.android import build  # not at import: the build reads this module's save_apk

        # the independent feature list's passes, beside the rounds (a finish-only continue runs no round: none start)
        inventory = Inventory(m, run, backend.name, model, effort, relay.stopping if relay is not None else None,
                              state)
        ios = source_platform.recorded(m) == "ios"
        from harmonify.ios import build as ios_build

        step3 = ios_build.step3 if ios else build.step3
        if left is None and build.pending(m, ai.record(m)) and (stop := step3(m, run, state, backend, relay)):
            outcome = stop  # a low disk, an account ending in a build-fix round: the continue resumes it
        elif left is None and ios and (why := _ios_start(run, m, state, phones)):
            outcome = ("error", why)  # the Simulator, the install or WebDriverAgent: the continue tries again
        else:
            if left is None and not ios:
                _original(run, m, agent, phones, state, switched=moved)
            if steps is not None:  # "The app does not build" is settled by harmonify's own build of the project
                from harmonify.agent.hmfy import build as hmfy_build

                steps.builds = lambda: hmfy_build.run(m.work / "migrated")[0] == 0
                steps.relay = relay
            outcome = _until_finished(run, m, model, agent, serial, current, state, phones, relay, backend,  # type: ignore[arg-type]
                                      effort, signer, bundle, left, inventory, steps)
    except Stopped as e:
        outcome = (e.reason, "")
        LOG.info(f"stopped by {e}")
        raise
    except EOFError:  # the terminal went away during a question under the screen: as a closed window
        outcome = ("interrupted", "")
        LOG.info("stopped: the terminal closed during a question")
        raise Stopped("interrupted", "EOF") from None
    except finish.FinishError as e:  # a busy or unreadable file, a build with no result; a continue goes on
        outcome, failed = ("finish-failed", str(e)), e
        LOG.error(f"step 7 failed: {e}")
    except BaseException as e:  # a ConfigError or "stopping: ..." SystemExit included
        outcome = ("error", str(e).partition("\n")[0] or type(e).__name__)
        LOG.error(f"the run ended on an error: {type(e).__name__}: {e}", exc_info=True)
        raise
    finally:
        outcome = _end(run, relay, m, current, outcome, state, failed, phones, inventory)
    return outcome


def _sweep_simulators(m: Migration) -> None:
    """Deletes a killed run's Simulator (it holds the test account's login) even when this run starts none. Never a
    live run's: only those whose lock is free."""
    if source_platform.recorded(m) != "ios" or (x := xcode.installed()) is None:
        return
    from harmonify.ios import build as ios_build, device

    try:
        if ios_build.ios_kind(layout.open(m.folder)[1]) == "iphone":
            device.sweep_iphone(m)  # a killed run's original and its keychain items
        else:
            simulator.sweep(x)
    except (config.ConfigError, OSError, subprocess.SubprocessError) as e:
        LOG.warning(f"a killed run's original couldn't be deleted: {e}")


def _ios_failed(m: Migration, e: config.ConfigError | OSError | subprocess.SubprocessError, first: bool = True) -> str:
    """Why the original couldn't run, in the user's language. Recorded as not installed only at the run's `first`
    start: after rounds in the Simulator the report would wrongly say they compared with the source code only."""
    from harmonify.ios import build as ios_build

    why = str(e.code if isinstance(e, SystemExit) else e) or type(e).__name__
    on_iphone = ios_build.ios_kind(layout.open(m.folder)[1]) == "iphone"
    LOG.error(f"the {'iPhone' if on_iphone else 'iOS Simulator'} couldn't run the original app: {why}")
    if first:
        records.append(m, "original-app", installed=False, device="", why=why[:200])
    keyed = t(e.key, **e.params) if isinstance(e, config.ConfigError) and e.key else ""
    if on_iphone:
        return keyed or t("ios_run.iphone_failed", reason=why)
    return t("migrate.ios_simulator_failed", why=keyed or why)


def _ios_start(run: Run, m: Migration, state: State, phones: Phones) -> str:
    """Starts the original in the run's own iOS Simulator; its UDID becomes the fixed source device, which no adb
    reaches. Returns why it couldn't start, else ""."""
    from harmonify.android.build import ORIGINAL_APP
    from harmonify.ios import device

    if not (m.records / ORIGINAL_APP).is_dir():
        state.source = ""
        return ""
    try:
        phones.ios = d = device.start(run, m, state)
    except (config.ConfigError, OSError, subprocess.SubprocessError) as e:
        return _ios_failed(m, e)
    phones.source, phones.source_fixed = d.udid, True
    LOG.info(f"the original app runs on the iPhone {d.udid}" if d.kind == "iphone" else
             f"the original app runs in the iOS Simulator {d.udid}, WebDriverAgent on port {d.port}")
    return ""


def _until_finished(run: Run, m: Migration, model: str, agent: tuple[int, str, str], serial: str, current: list,
                    state: State, phones: Phones, relay: Relay, backend: Backend, effort: str,
                    signer: signing.Signer | None, bundle: str, left: finish.Pending | None,
                    inventory: Inventory | None = None, steps: Steps | None = None) -> tuple[str, str]:
    """Rounds until the loop decides the run is over, then the final build: a failed one sends the work back to the
    AI. A built and installed app, or a second failed build after no-progress, is the run's ending. In the
    interactive fix mode a failed final build is never sent back by itself: it becomes the next opening's first
    issue."""
    progress = endings.Progress()
    after = left.ending if left is not None else ""
    resumed = left is not None
    inspect = partial(inspection.run, m, inventory, state) if inventory is not None else None
    while True:
        if left is None:
            reason, text = _sessions(run, m, model, agent, serial, current, phones.source, state, phones, relay,
                                     backend, effort, progress, inventory, steps)
            if reason not in ("done", "no-progress"):
                return reason, text
            after = "done" if records.is_done(m) else reason  # a DONE written in the last quiet round counts
        elif left.step == "step8":  # the check has its result, or `finishing` is recorded: leftovers, and no check
            inspection.recover(m)
            inspection.skipped(m, None, inspection.STOPPED_BEFORE)
            finish.finishing(m, left.ending)  # an install recorded without it
            return left.ending, ""
        once = after == "done" and progress.held  # a DONE that won over a no-progress: one more try, as after it
        if left is not None and left.step == "check":
            inspection.recover(m)
            state.begin("final")
            finish.check_installed(m, state, left.snapshot, after, inspect)
            got = "installed"
        else:
            try:
                got = finish.final_build(run, m, state, phones, signer, bundle, after, once,  # type: ignore[arg-type]
                                         inspect=inspect, resumed=resumed)
            except finish.FinishError as e:
                backs = (t("final.back"), t("final.back_once"))
                state.change_notices(lambda notices: [x for x in notices if x not in backs])
                if not (e.build and resumed and finish.build_stopped_before(m)):
                    e.after = after  # run-end keeps it: the continue finishes step 7 (finish.pending)
                    raise
                LOG.warning(f"the final build stopped the run twice: back to the AI ({e})")
                got = finish.build_back(m, state, after, e)
        left = None
        if steps is not None and got != "installed":
            state.change_notices(lambda notices: [x for x in notices if x not in (t("final.back"), t("final.back_once"))]
                                 + [t("issues.end.build_failed")])
            return "stopped", ""
        if got in ("installed", "failed"):
            # the run is finished and its list final: the report's AI texts translated when its Chinese report needs
            # them (an older migration's AI wrote English), a stop still stopping it
            if inventory is not None and language.translated(m):
                translation.run(m, inventory, state)
                if state.billing:
                    state.recost()
            return (after, "") if got == "installed" else ("final-build-failed", "")
        if resumed:
            backs = (t("final.back"), t("final.back_once"))
            state.change_notices(lambda notices: [x for x in notices if x not in backs] + [t("final.back_later")])
            return "stopped", ""
        if after == "no-progress" or once:  # one more try with both counts reset
            progress = endings.Progress()


def _version() -> str:
    try:
        return importlib.metadata.version("harmonify")
    except Exception:
        return "?"


def _tools_version() -> str:
    try:
        data = json.loads((config.harmonyos_tools_dir() / "sdk/default/sdk-pkg.json").read_text(encoding="utf-8"))
        return str(data["data"]["platformVersion"])
    except (Exception, SystemExit):  # a ConfigError is a SystemExit
        return "?"


def _record_start(m: Migration, backend: Backend, model: str, effort: str, tool_version: str, serial: str,
                  source: str) -> bool:
    """Writes the run-start record. True when the emulator's AVD home differs from the last run's: a new emulator,
    so the original app is installed again."""
    extra: dict[str, object] = {}
    if source == "emulator":
        try:
            extra = {"emulator_image": emulator.image_revision(), "emulator_abi": emulator.android_sdk.ABI,
                     "avd_home": str(emulator.avd_home())}
        except config.ConfigError:  # a tool folder breaking a rule: the emulator's start says so
            pass
    last = [r for r in records.read(m) if r.get("type") == "run-start" and r.get("source") == "emulator"]
    records.append(m, "run-start", sync=True, harmonify=_version(), ai=backend.name, login=backend.login_kind(m),
                   tool_version=tool_version or "?", model=model, effort=effort, hm_serial=serial, source=source,
                   # the customer's own AI service this run is on: status names its host from here
                   **({"custom": backend.service.record()} if backend.name == "custom" else {}),  # type: ignore[attr-defined]
                   **extra)
    return bool(extra) and bool(last) and last[-1].get("avd_home") != extra["avd_home"]


def _device(source: str) -> str:
    return t("device.name.emulator") if source == "emulator" else t("device.name.phone", serial=source)


def _install_failure(out: str) -> tuple[str, str]:
    """(why key, adb's code) of a failed install. Keys in APK_SIDE and parse errors can't change on this device;
    other_signature only by the user; storage, a timeout and everything else (no device, not authorised) can."""
    found = re.search(r"\b(INSTALL_(?:PARSE_)?FAILED_[A-Z_]+)", out)
    code = found[1] if found else ""
    if blocked := next((c for c in phone_state.BLOCKED_INSTALL if c in out), None):  # a phone maker's switch
        return "blocked", blocked
    if code in APK_SIDE or code.startswith("INSTALL_PARSE_FAILED_"):
        return APK_SIDE.get(code, "bad"), code
    return {"INSTALL_FAILED_UPDATE_INCOMPATIBLE": "other_signature",
            "INSTALL_FAILED_INSUFFICIENT_STORAGE": "storage"}.get(code, "other"), code


def _original(run: Run, m: Migration, agent: tuple[int, str, str], phones: Phones, state: State | None,
              switched: bool = False) -> None:
    """The original app on the run's source device before the next round. On a matched real Android phone a failure
    waits in a pause until another phone, the emulator or going on without the running app ends it."""
    phones.recheck = phones.retry = False
    if state is not None:  # this try supersedes what was said about trying again: only a phone's failure says it anew
        drop = (t("migrate.install_retry_round"), t("migrate.install_retry_replug"))
        state.change_notices(lambda notices: [x for x in notices if x not in drop])
    _library_resources(m)
    while not phones.source_only:
        why, key = _install_original(run, m, phones.source, agent, phones.hm, state, switched=switched,
                                     phone=phones.android, run_tag=phones.run_tag)
        if not why or not phones.android:
            if not why and state is not None and state.source and phones.said:  # the app runs: no failure is true
                _say_failed(state, phones, phones.source)
            return
        if key == "not_ours":  # the user's own app with this ID: replaced only on a yes, then tried again
            phones.replace_pause("android", phones.source, _package(m))
            continue
        if key in ("blocked", "storage"):  # a phone's switch or question, or a full phone: a pause
            serial = phones.source  # that tries again by itself

            def retried(serial: str = serial) -> bool:
                if not any(d.serial == serial and d.ready for d in matching.listed("android", details=False)):
                    phones.recheck = True  # unplugged: the missing-phone poll waits for it, then this comes again
                    return True
                return not _install_original(run, m, serial, agent, phones.hm, state, switched=True, phone=True,
                                             run_tag=phones.run_tag)[0]

            if key == "blocked":
                phones.install_blocked(serial, retried)
            else:
                size = sum(p.stat().st_size for p in (m.records / ORIGINAL_APK, *original_parts(m)))
                size = f"{max(1, size >> 20)} MB"
                phones.storage_pause("android", serial, size, retried)
            return
        if key not in CANT_RUN:  # the device's side (storage, offline, a timeout): said, and tried again once
            # before a later round; not after a timeout (each try can take minutes) or a second failure on this phone,
            # until an Android wait or another phone
            phones.retry = key != "timeout" and phones.source not in phones.failed
            phones.failed.add(phones.source)
            if state is not None:
                _say_failed(state, phones, phones.source, why, phones.retry)
                attention.attention(state, "source-only", "notify.source_only", name=m.name, why=why)
            return
        phones.cant_run(phones.source, why)
        switched = True


def _say_failed(state: State, phones: Phones, source: str, why: str = "", again: bool = False) -> None:
    """The screen's notices for a failure on a real phone's side: each reason once, and whether it is tried again.
    No `why`: the app runs on a device now, so every earlier failure line leaves."""
    retry, replug = t("migrate.install_retry_round"), t("migrate.install_retry_replug")
    if not why:
        gone = {x for lines in phones.said.values() for x in lines} | {retry, replug}
        phones.said.clear()
        state.change_notices(lambda notices: [x for x in notices if x not in gone])
        return
    old = phones.said.setdefault(source, [])
    if (line := t("migrate.install_failed", device=_device(source), why=why)) not in old:
        old.append(line)
    def change(notices: list[str]) -> list[str]:
        kept = [x for x in notices if x not in (retry, replug)]
        return kept + [x for x in old if x not in kept] + [retry if again else replug]

    state.change_notices(change)


def _install_original(run: Run, m: Migration, source: str, agent: tuple[int, str, str], serial: str,
                      state: State | None = None, switched: bool = False,
                      phone: bool = False, run_tag: str | None = None) -> tuple[str, str]:
    """Installs the saved APK on the source device unless it is there already or can't run there. On a phone, an app
    harmonify didn't install is replaced only on the user's yes (else the key is "not_ours"); on a confirmed
    migration phone any other copy goes first with its data. A failure never stops the run: it goes on with the
    source code only. Returns the failure's reason in the user's language and its key, ("", "") otherwise."""
    state = state or State(m)
    _sweep_apk_copies(m)
    apk = m.records / ORIGINAL_APK
    if not apk.is_file():
        state.source = ""
        return "", ""
    record = layout.open(m.folder)[1]
    state.source = original_source(m, record, source)
    if not state.source:
        return "", ""
    package = _package(m)  # the APK's own: a debug build's ID often carries a suffix the record's app_id lacks
    on = Device("android", source, "device")
    yes = False  # the user's yes for the app on this phone, as it is now
    # a confirmed migration phone: any copy there goes first, its data with it, unless it is this migration's clean one
    fresh = phone and bool(package) and hap_install.migration_phone(source, "android")
    if phone:  # a real phone: its own package list says, and the installs index whose app it is
        present = matching.has_app(source, package) if package else False
        if present is None:  # can't say: never an install that could go over the user's app unasked
            text = "the phone's app list can't be read"
            return t("install.why.other", text=text), "other"
        now = phone_state.app_updated(on, package) if present else ""
        if present and installs.ours("android", source, package, now):
            clean = _clean(m, source, now)
            if clean or not fresh:  # a confirmed migration phone keeps only this migration's clean copy
                records.append(m, "original-app", installed=True, device=source, why="", clean=clean, updated=now)
                return "", ""
        yes = present and installs.seen(record, "android", source) == now
        if present and not yes and not fresh:  # never installed over the user's own app without a yes
            return t("pause.replace", kind=t("device.kind.android"), serial=source, app=package), "not_ours"
    else:  # the emulator or a fixed device: the record says, unless the device was just switched or its package
        # list says the app is gone (a wiped emulator); can't say: the record
        present = False
        _before_session(run, source, run_tag, state.activity)  # booted: its package list can be read
        where = emulator.serial() if source == "emulator" else source
        if record.get("source_apk") is True and not switched and \
                (not package or not where or matching.has_app(where, package) is not False):
            # harmonify's emulator is test data only; a fixed device's app is never proven harmonify's
            records.append(m, "original-app", installed=True, device=source, why="", clean=source == "emulator")
            return "", ""
    # replaced when its signature differs: on harmonify's emulator always, on a phone only on the user's yes
    allowed = (not phone and source == "emulator") or yes
    # an empty place on a phone, read before the install: no trace of the app in its package manager (an app
    # uninstalled with its data kept gets that data back from an install of the same signature); can't say: not empty
    empty = phone and bool(package) and not present and matching.has_trace(source, package) is False
    state.begin("original")
    values = write_agent_files(m.work, agent, serial, source_device=source, data=m.data)
    if phone:
        _before_session(run, source, run_tag, state.activity)
    parts = original_parts(m)
    missing = _missing(apk, parts, emulator.serial() if source == "emulator" else source)
    late = ""  # set before the start: a start that fails (OSError) reaches the timeout check below too
    out, ok = "", False
    if not missing:  # never an install that can't start (too old an Android, no processor for its code): the check says why
        state.activity.set("installing_original")
        LOG.info(f"installing the original app on {source}")
        # in the run's own unit, as every process a run starts: a killed harmonify ends it too. Its output goes to a file,
        # not a pipe: a server it starts can't hold harmonify's read open
        with tempfile.TemporaryFile() as log_file:
            try:
                p = run.start("install", [sys.executable, "-I", "-X", "utf8", "-m", "harmonify.agent.hmfy", "src-install",
                                          str(apk), *([package] if (allowed or fresh) and package else []),
                                          *(["--fresh"] if fresh else []), *([f"--parts={m.records / ORIGINAL_PARTS}"] if parts else [])], cwd=m.work, env=system_env.allowed() | values | {"HARMONIFY_SETUP": "1"},
                              stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT)
                try:
                    ok = system.wait(p, INSTALL_SECONDS) == 0
                except subprocess.TimeoutExpired:
                    ok, late = False, f"no answer within {INSTALL_SECONDS // 60} min"
                finally:
                    run.stop("install", grace=10)  # whatever is left of its unit
                log_file.seek(0)
                out = (log_file.read().decode(errors="replace").strip() + "\n" + late).strip()
            except OSError as e:
                out, ok = str(e), False
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    # an uninstall line's Failure (--fresh on a phone without the app) is not the install's
    if ok and "Success" in lines and not any("Failure" in x for x in lines if not x.startswith("uninstall:")):
        with contextlib.suppress(OSError):  # unrecorded: the next start installs it again
            layout.write_record(m, {k: v for k, v in record.items() if k != "source_apk_failed"} | {"source_apk": True})
        # clean: its data is harmonify's alone. An install -r over a copy already there keeps that copy's data,
        # which may be the phone owner's; src-install's uninstall line saying Success means the old copy and its data
        # went first (adb uninstall without -k). `updated` binds the record to this very install (src-fresh's proof)
        clean = source == "emulator" or empty or \
            any(line.startswith("uninstall:") and "Success" in line.split() for line in lines)
        # a permission reading a crashed round left there predates this copy: never granted back onto it
        phone_state.keep_grants(Device("android", emulator.serial() or "", "device", emulator.AVD)
                                if source == "emulator" else on, package, None)
        updated = phone_state.app_updated(on, package) if phone and package else ""
        records.append(m, "original-app", installed=True, device=source, why="", clean=clean, updated=updated)
        if phone and package:  # an app the user had there and allowed replacing is harmonify's now
            installs.remember("android", source, package, m.name, updated)
            if yes:  # the yes is spent
                records.append(m, "replace", kind="android", serial=source, app=package)
                installs.used_up(m, "android", source)
        LOG.info(f"the original app is installed on {source}")
        state.end("original")
        return "", ""
    key, code = ("needs", "") if missing else _install_failure(out)
    if late or "TimeoutExpired" in out:  # harmonify's limit, or adb's own in src-install
        key = "timeout"
    text = "; ".join(missing) if missing else (lines or ["?"])[-1][:200]
    app_id = package  # the uninstall advice names the APK's own package, never a store app's
    LOG.warning(f"installing the original app failed on {source} ({code or 'no install code'}): {text}; the run "
                "compares with the source code only")
    records.append(m, "original-app", installed=False, device=source, why=key if key != "other" else text)
    device = _device(source)
    # an unreadable package: adb's own line, never an uninstall line with no package in it
    why = t(f"install.why.{'other' if key == 'other_signature' and not package or key == 'blocked' else key}",
            text=text, app_id=app_id, name=m.name, device=device)
    state.source = ""  # the source code only
    state.end("original")
    if phone:  # another device may run it, or this one later: the caller decides
        return why, key
    attention.attention(state, "source-only", "notify.source_only", name=m.name, why=why)
    keep = key if key in (*APK_SIDE.values(), "needs", "other_signature") else None
    with contextlib.suppress(OSError):  # a record that can't be written: the next start tries again
        layout.write_record(m, {k: v for k, v in record.items() if k != "source_apk_failed"}
                            | ({"source_apk_failed": keep} if keep else {}))
    project = record.get("project")
    retry, no_retry = t("migrate.install_retry"), t("migrate.install_no_retry", device=device)
    ways = t("migrate.install_ways", project=host.shell_quote(project) if isinstance(project, str) and project
             else "<project folder>")
    # each line once however often it fails; only this failure's retry line stays (the two contradict)
    lines = (t("migrate.install_failed", device=device, why=why),
             no_retry if keep and keep != "other_signature" else retry, ways)

    def change(notices: list[str]) -> list[str]:
        kept = [x for x in notices if x not in (retry, no_retry, ways)]
        return kept + [x for x in lines if x not in kept]

    state.change_notices(change)
    return why, key


def _missing(apk: Path, parts: list[Path], device: str) -> list[str]:
    """What stops the APK, with a split set's `parts`, on the Android device (matching.blockers); [] when it can run
    or either can't be read."""
    try:
        needs = apk_file.needs(apk, parts)
    except ValueError:
        return []
    found = matching.facts(device) if device else None
    return matching.blockers(needs, found) if found is not None else []


def _clean(m: Migration, source: str, updated: str) -> bool:
    """The last `original-app` record's `clean` for `source`, kept only while the app on the phone is still the copy
    that record describes (its `updated`, read and equal)."""
    last = [r for r in records.read(m) if r.get("type") == "original-app" and r.get("device") == source]
    return bool(last) and last[-1].get("clean") is True and bool(updated) and last[-1].get("updated") == updated


def _package(m: Migration) -> str:
    """The original app's ID: an iOS one's saved .app's own bundle ID (a given app may be another configuration's
    than the record's app_id), else the record's; else the saved APK's own package; "" when it can't be read."""
    if source_platform.recorded(m) == "ios":
        from harmonify.ios import device

        app_id = device.bundle_id(m) or layout.open(m.folder)[1].get("app_id")
        return app_id if isinstance(app_id, str) else ""
    try:
        return apk_file.package(m.records / ORIGINAL_APK)
    except (ValueError, OSError):
        return ""


def _source_package(m: Migration, source: str) -> str:
    """The original app's package when this run's last `original-app` record says harmonify installed it on `source`
    (on an iPhone the bundle ID harmonify signed it with, not the app's own); else "" (source code only, or a failed
    install)."""
    recs = records.read(m)
    last = [r for r in recs[verdicts._run_start(recs) + 1:] if r.get("type") == "original-app"]
    if not last or last[-1].get("installed") is not True or last[-1].get("device") != source:
        return ""
    bundle = last[-1].get("bundle")
    return bundle if isinstance(bundle, str) and bundle else _package(m)


def original_source(m: Migration, record: dict[str, object], source: str) -> str:
    """Where this run's original app runs, or "" when it compares with the source code only: no saved app, or one
    that can't run on this kind of device."""
    from harmonify.android.build import ORIGINAL_APP

    failed = record.get("source_apk_failed")
    saved = (m.records / ORIGINAL_APK).is_file() or (m.records / ORIGINAL_APP).is_dir()
    if not saved or (failed and failed != "other_signature"):
        return ""
    return source


def original_parts(m: Migration) -> list[Path]:
    """The saved split set's parts, installed with its base APK; [] for a whole APK."""
    return sorted((m.records / ORIGINAL_PARTS).glob("*.apk"))


def _sweep_apk_copies(m: Migration) -> None:
    """Deletes the temp copies a killed save_apk left (a set's parts: a folder). Under the run lock."""
    for stale in m.records.glob(f"{APK_TMP}*"):
        with contextlib.suppress(OSError):
            files.remove_tree(m.data, f"records/{stale.name}")


def save_app(m: Migration, app: Path) -> None:
    """Saves `app`, an iOS app given with --apk, as the migration's original, its last one replaced. Under the run
    lock; the mark first, as save_apk: a kill leaves the old app or the new one, never one harmonify deletes at done
    as its own build."""
    from harmonify.ios import given

    record = layout.open(m.folder)[1]
    layout.write_record(m, {k: v for k, v in record.items() if k not in ("source_apk_failed", "source_apk_built")}
                        | {"source_apk": False})
    given.keep(app, m.data)


def save_apk(m: Migration, apk: Path) -> None:
    """Saves `apk` (an APK or a split set: android.given) as the migration's original app (--app), by temp copies
    renamed over the old ones. Under the run lock; a kill or a refused rename leaves the old app whole, the new one
    whole or no saved app, and temp copies the next start deletes. Where parts move (an old set's out, a new set's
    in), the old base APK is set aside first: a base APK is never left without its parts or beside another's, where
    its install would count as the original's."""
    from harmonify.android import given

    _sweep_apk_copies(m)
    # mode 600, as scaffold's copy; O_EXCL; through the pinned harmonify-data/
    token = secrets.token_hex(8)
    tmp, parts, old = f"records/{APK_TMP}{token}.apk", f"records/{APK_TMP}{token}", f"records/{APK_TMP}{token}-old"
    try:
        split = given.save(apk, m.data, tmp, parts)
        # the mark first: a kill between the two leaves the old APK unmarked (tried once more, marked again), never
        # the new one marked as failed
        record = layout.open(m.folder)[1]
        # source_apk_built cleared too: an APK the user gives isn't deleted at done as one harmonify built. Another
        # app brings other library resources: their list is read again at the next run start
        packed = record.get("resources")
        again = {"resources": {k: v for k, v in packed.items() if k != "library"}} if isinstance(packed, dict) else {}
        # an older harmonify refuses a set's migration naming the version that made it so: this one
        newer = {"format": layout.PARTS_FORMAT, "harmonify": _version()} \
            if split and int(str(record["format"])) < layout.PARTS_FORMAT else {}
        layout.write_record(m, {k: v for k, v in record.items()
                                if k not in ("source_apk_failed", "source_apk_built", "library_resources")}
                            | {"source_apk": False} | again | newer)
        had_parts = (m.records / ORIGINAL_PARTS).exists()
        # renamed, not deleted: a rename refused (a file held open: Windows) raises before anything moved
        if (split or had_parts) and (m.records / ORIGINAL_APK).is_file():
            files.rename_beneath(m.data, f"records/{ORIGINAL_APK}", m.data, f"{old}.apk")
        if had_parts:  # set aside whole, never part of it gone
            files.rename_beneath(m.data, f"records/{ORIGINAL_PARTS}", m.data, old)
        if split:
            files.rename_beneath(m.data, parts, m.data, f"records/{ORIGINAL_PARTS}")
        files.rename_beneath(m.data, tmp, m.data, f"records/{ORIGINAL_APK}")
        for left in (old, f"{old}.apk"):
            with contextlib.suppress(OSError, files.Replaced):  # else the next start's sweep
                files.remove_tree(m.data, left)
    except BaseException as e:
        for left in (tmp, parts):
            with contextlib.suppress(OSError, files.Replaced):
                files.remove_tree(m.data, left)
        if not isinstance(e, OSError):
            raise
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            free = shutil.disk_usage(m.records).free
            raise config.ConfigError.keyed("migrate.copy_space", folder=m.records,
                                           need=f"{apk.stat().st_size >> 20} MB", free=f"{free >> 20} MB") from None
        raise config.unwritable(m.records, e) from None
    files.fsync_dir(m.records)
    LOG.info(f"saved {apk} as the original app; installed before the next round")


def _record_end(m: Migration, outcome: tuple[str, str], low: dict[str, object] | None = None,
                extra: dict[str, object] | None = None) -> None:
    """The run-end record: done only after step 8. `low`: the low disk's path and free bytes, kept with a disk-full
    end; `extra`: a failed step 7's or 8's details, which finish.pending reads."""
    reason, text = outcome
    # masked before the cut, as the log does: no half secret survives the cut
    records.append(m, "run-end", sync=True, reason=reason, n=records.last_round(m), text=ending_text(reason, masking.active().text(text)),
                   **((low or {}) if reason == "disk-full" else {}), **(extra or {}))
    head = f"run end: {reason}" + (": " if text else "")
    LOG.info(head + text, extra={"cut": len(head) + 300})  # the log cuts after masking: no half secret survives a cut


def _fixed_a_build(m: Migration) -> bool:
    """Whether the AI worked in a build-fix round before any round: that run has a short report too."""
    from harmonify.report import facts

    return bool(facts.before_rounds(m))


def _write_report(m: Migration, state: State | None = None) -> None:
    """The run's report; an error is logged and never fails or delays the stop."""
    if state is not None:
        state.begin("report")
    try:
        from harmonify.report import render  # only at the end: a broken report module can't stop a run starting

        render.write(m)
    except (KeyboardInterrupt, Stopped):
        raise
    except BaseException as e:
        log.logger("report").error(f"report: {type(e).__name__}: {e}", exc_info=True)


def _end(run: Run, relay: Relay | None, m: Migration, current: list, outcome: tuple[str, str],
         state: State | None = None, failed: finish.FinishError | None = None, phones: Phones | None = None,
         inventory: Inventory | None = None) -> tuple[str, str]:
    """Ends the run in order, each step on its own so a failure never skips the next: requests, the session, the
    devices, the units, then step 8 when finishing, the run-end record and the report. Returns how the run ended."""
    try:
        _quiet()
    except Stopped:  # signal.signal runs a pending handler first: a signal right at a normal end
        _quiet()
    steps: list[Callable[[], object]] = [
        relay.refuse if relay else lambda: None,
        lambda: relay and relay.mailbox and relay.mailbox.stop(),
        lambda: current and _end_session(run, m, *current[:2], "stopped", *current[2:]),  # [n, t0, reader, streamlog]
        lambda: inventory and inventory.stop(),
        relay.wait if relay else lambda: None,
        # after an install in flight (it holds the phone's lock), while the emulator still runs
        lambda: phones and (current or phones.pending()) and phones.round_end(),
        lambda: run.running("emulator") and emulator.stop(run),
        # WebDriverAgent before the Simulator it runs in; one that ended by itself: its result bundle still goes
        lambda: wda.stop(run) if run.running(wda.UNIT) else wda.drop(),
        simulator.end,  # launchd's, so run.close never ends it
        lambda: phones and _end_iphone(m, phones.ios),  # the original and its keychain items off the customer's iPhone
        lambda: denials.to(None),  # every box's record written, the system log's reader ended
        lambda: (w := sys.modules.get("harmonify.system.box.windows")) and setattr(w, "NOTICE", None),  # the screen's
        run.close,
    ]
    extra: dict[str, object] = {} if failed is None else \
        {"key": failed.key, "path": failed.path, "why": failed.why, "after": failed.after, "build": failed.build}
    finished = outcome[0] in finish.ENDINGS and (p := finish.pending(m)) is not None and \
        p.step == "step8"

    def step8() -> None:
        nonlocal outcome
        try:
            inspection.recover(m)
            finish.finish(m)
        except finish.FinishError as e:
            LOG.error(f"step 8 failed: {e}")
            outcome = ("finish-failed", str(e))
            extra.update(key=e.key, path=e.path, why=e.why)
        except files.Replaced as e:  # harmonify-data/ replaced: nothing moved or deleted, never finished
            LOG.error(f"step 8 stopped: {e}")
            outcome = ("error", replaced(e))

    if finished:
        steps.append(step8)
    # a refusal the relay met while the stop let its install finish: never counted as done either
    steps += [lambda: relay and relay.signing_problem and _signing_not_done(m, relay.signing_problem),
              lambda: phones and (state or State(m)).notices.extend(phones.set_back()),
              lambda: _record_end(m, outcome, state.disk if state is not None else {}, extra),
              lambda: (records.last_round(m) > 0 or finished or _fixed_a_build(m)) and _write_report(m, state)]
    for step in steps:
        try:
            step()
        except BaseException as e:  # a failure never skips the next step
            _say(f"while stopping: {type(e).__name__}: {e}")
    return outcome


def _tmp(work: Path) -> Path:
    return work / ".harmonify/tmp"


def _drop_tmp(work: Path) -> None:
    """Deletes <work>/.harmonify/tmp, never through a link: the agent writes in the work folder. Read-only folders
    (cp keeps the source copy's modes) are deleted too."""
    files.remove_tree(work, ".harmonify/tmp")  # a junction at .harmonify is a link here too


def _before_session(run: Run, source: str, run_tag: str | None, activity: Activity | None = None,
                    android: bool = True) -> None:
    """The shared servers, then the Android emulator when it is the source device: a cold boot can outlast one of
    the agent's commands. A failure is only logged: the agent's tool reports it when the agent needs the device."""
    start_servers(SERVERS.info, "hdc", *(["adb"] if android else []))
    if android and source == "emulator":
        if activity is not None:  # the caller sets the next step's word after it
            activity.set("emulator")
        try:
            _mark_emulator(emulator.ensure(run, EMULATOR.info), run_tag)
        except (SystemExit, config.ConfigError) as e:
            EMULATOR.warning(f"Android emulator: {e.code if isinstance(e, SystemExit) else e}")


def _mark_emulator(serial: str | None, tag: str | None, wait: float = phone_state.LOCK_WAIT,
                   stop: threading.Event | None = None) -> None:
    """`tag` None: this run's start isn't recorded yet, so no mark."""
    if serial and tag is not None:
        mark_device(Device("android", serial, "device", emulator.AVD), src_lock("emulator"), tag, wait=wait, stop=stop)


def _copy_stream(pipe: IO[bytes], out: IO[bytes], feed: Callable[[str], None],
                 activity: Activity | None = None, heard: Callable[[bytes], bytes] | None = None,
                 keep: Callable[[bytes], bool] = lambda _: True) -> None:
    """Copies the session's stdout, masked, into its stream file, the log's parser and the live screen. `heard`: an
    open session's own reader (harmonify.migration.talk), which gets each line first as the tool wrote it and returns
    it as every other reader gets it, b"" for none of theirs. `keep`: whether a line goes into the file
    (Backend.saved); every reader gets it either way. Errors are caught per line and the draining goes on, so
    a full disk or a parser bug never blocks the AI tool's output."""
    failed: set[tuple[str, str]] = set()

    def write(line: bytes) -> None:
        if not keep(line):
            return
        out.write(masking.active().line(line))
        out.flush()  # whole lines on disk as they come: readers skip only a torn last one

    steps: list[tuple[str, Callable[[bytes], object]]] = [
        ("copying the session's stream", write),
        ("logging the session's stream", lambda b: feed(b.decode("utf-8", "replace")))]
    if activity is not None:
        steps.append(("reading the session's activity", lambda b: activity.feed(b.decode("utf-8", "replace"))))
    if heard is not None:
        steps.insert(0, ("reading the session's replies", heard))
    try:
        for line in pipe:
            for what, step in steps:
                try:
                    shaped = step(line)
                except Exception as e:
                    if (what, type(e).__name__) not in failed:  # once per kind of failure
                        failed.add((what, type(e).__name__))
                        with contextlib.suppress(Exception):
                            log.logger("session").error(f"{what} failed: {e!r}; going on", exc_info=True)
                    continue
                if step is heard:
                    line = shaped  # type: ignore[assignment]
                    if not line:
                        break
    finally:
        for f in (out, pipe):
            with contextlib.suppress(OSError):
                f.close()


def session_started(m: Migration, backend: Backend, kind: str, stream: Path, **fields: object) -> None:
    """Writes a session's synced `session-start` record and tells the backend its stream. `kind`: the type of the
    record its end writes."""
    records.append(m, "session-start", sync=True, kind=kind, stream=stream.name, **fields)
    try:
        backend.session_started(m, stream)
    except Exception as e:  # counting never stops a session
        LOG.warning(f"session start ({stream.name}): {e!r}")


def _end_session(run: Run, m: Migration, n: int, t0: float, code: int | str,
                 reader: threading.Thread | None = None, streamlog: StreamLog | None = None,
                 backend: Backend | None = None) -> Ended | None:
    """Ends session `n`, waits for its stream copy to drain and cleans up after it. Returns the stream's last end
    event: a session can print two. `streamlog` holds the raw start event, since the saved stream is masked."""
    backend = backend or (streamlog.backend if streamlog is not None else ai.get("claude"))
    run.stop(f"session{n}", grace=10)
    if reader:  # the unit's kill closed every copy of the pipe's write end: EOF
        reader.join(10)
        if reader.is_alive():
            LOG.warning(f"session {n}'s stream copy still runs 10 s after the session ended")
    ended, times = records.utc(), streamlog.times() if streamlog is not None else {}
    try:  # a cleanup error must not stop the run
        _drop_tmp(m.work)
    except OSError as e:
        LOG.warning(f"deleting {_tmp(m.work)} failed: {e!r}")
    stream = m.sessions / f"{n}.jsonl"
    try:  # the session has ended; a cleanup error must not stop the run. First: it reads the tool's log to its end
        backend.after_round(m, streamlog.started if streamlog is not None else None, stream, "migrate", code)
    except Exception as e:
        LOG.warning(f"cleanup failed: {e!r}")
    counts = session_log.read(m, stream)  # from the tool's log: right on a killed round too
    compactions = counts.compactions if counts else None
    records.append(m, "round", n=n, start=records.utc(t0), end=ended, exit=code, stream=f"{n}.jsonl",
                   compactions=compactions, **times)
    end = endings.ended(stream, backend)
    turns, tokens = (end.turns, end.tokens) if end else (None, Tokens())
    if counts:  # a killed round has no end event, and Codex's never counts turns; the end's tokens can count more
        logged = Tokens(max(counts.input - counts.cached, 0), counts.cache_write, counts.cached, counts.output)
        turns = counts.turns if turns is None else turns
        tokens = max(tokens, logged, key=lambda t: t.input + t.cache_write + t.cache_read + t.output)
    head = (f"session {n} end: exit {code}, {(time.time() - t0) / 60:.0f} min, turns {turns}, "
            f"compactions {compactions}, {tokens}"
            # Claude Code's own estimate at Anthropic's prices: none for Codex, nor for another service's prices
            + (f", cost-estimate ${(end and end.cost_usd) or 0:.2f}" if backend.name == "claude" else "") + ": ")
    # the end's text cut at 300 by the log handler, after masking
    LOG.info(head + (end.text if end else "").replace("\n", " "), extra={"cut": len(head) + 300})
    return end


def _done(m: Migration) -> bool:
    """JOURNAL.md says DONE, every feature row is closed and the app has its own name and version. A DONE that
    fails either becomes NOT DONE with the reason: the AI's own DONE never ends a run while the list is open."""
    work = m.work
    lines = records.journal(work)  # read once: is_done would read it again
    if not records.journal_says_done(lines):
        return False
    if not (why := _finish_blocker(m)):
        if not (left := template_values_left(work / "migrated")):
            return True
        why = f"still the template's: {'; '.join(left)}; set them to the original app's name and version"
    try:
        _not_done(work, lines, why)
    except OSError as e:  # a full disk: the DONE is still refused, the run goes on
        LOG.warning(f"DONE refused, but JOURNAL.md couldn't be rewritten: {e!r}")
    else:
        LOG.warning(f"DONE refused: {why}")
    return False


def _end_iphone(m: Migration, d: object) -> None:
    from harmonify.ios import device

    if isinstance(d, device.Device) and d.kind == "iphone":
        device.end_iphone(m, d)


def _wda_restart(run, m: Migration, phones) -> bool:  # type: ignore[no-untyped-def]
    """The relay's `wda-restart`: whether WebDriverAgent had to start again; OSError when it can't."""
    from harmonify.ios import device

    if phones.ios is None:
        raise OSError("this run has no iOS Simulator")
    try:
        return device.restart(run, m, phones.ios)
    except (config.ConfigError, subprocess.SubprocessError) as e:
        raise OSError(str(e)) from None


def _library_resources(m: Migration) -> None:
    """Converts what the app's libraries define (colours, sizes, pictures) into ./migrated's resources, once: they
    can only be read from the built original, which the scaffold doesn't have yet."""
    from harmonify.agent.hmfy import resources

    try:
        record = layout.open(m.folder)[1]
    except config.ConfigError:
        return
    packed = record.get("resources")
    if not (isinstance(packed, dict) and "library" not in packed and (m.records / ORIGINAL_APK).is_file()):
        return
    try:
        source = m.work / "source"
        which = resources.scope(source, record, m.records / ORIGINAL_APK)
        done = resources.pack(source, m.work / "migrated", which, library=True)
        # the list too: harmonify deletes the app it built when the run is done, and the report is read after that
        layout.write_record(m, record | {"resources": packed | {"library": sum(done.values())},
                                         "library_resources": [list(x) for x in resources.library(source, which)]})
    except Exception as e:  # the app's files are unknown: its library resources then stay with the AI
        LOG.warning(f"library resources were not converted: {e!r}")


def _resources_blocker(m: Migration, data: dict) -> str:
    """The source's resources ./migrated doesn't use yet; "" when the record has no "resources" (an older
    migration, or one into the customer's own project)."""
    from harmonify.agent.hmfy import resources

    try:
        record = layout.open(m.folder)[1]
    except config.ConfigError:
        return ""
    if "resources" not in record:
        return ""
    return resources.blocker(m.work / "source", m.work / "migrated", resources.scope(m.work / "source", record), data)


def _resources_open(m: Migration) -> int:
    """How many of the source's resources ./migrated doesn't use or settle yet; 0 for a migration without them."""
    from harmonify.agent.hmfy import resources

    try:
        record = layout.open(m.folder)[1]
        if "resources" not in record:
            return 0
        source = m.work / "source"
        return len(resources.open_lines(source, m.work / "migrated", resources.scope(source, record),
                                        resources.closed_lines(features.load(m.data))))
    except (SystemExit, OSError, ValueError):
        return 0


def _finish_blocker(m: Migration) -> str:
    """Why the run can't be done yet (also what the customer wrote that no round gave the AI yet), "" when every
    feature row is closed. An unreadable list is never a finish."""
    try:
        data = features.load(m.data)
        return features.ready(data) or fix.blocker(m, data) or _resources_blocker(m, data) or talk.blocker(m)
    except (SystemExit, OSError) as e:
        return f"the feature list couldn't be read ({e})"


def _list_settled(m: Migration) -> bool:
    """Both list passes settled: no-progress and the backstop count only from then. Unreadable: not settled."""
    try:
        return features.settled(features.load(m.data))
    except (SystemExit, OSError):
        return False


def _counted_ever(m: Migration) -> set[str]:
    try:
        return features.counted_ever(features.load(m.data), fix.since(m))
    except (SystemExit, OSError):
        return set()


def _write_done(work: Path) -> bool:
    """harmonify's DONE as JOURNAL.md's first line; True when it couldn't be written (the loop top assumes it)."""
    try:
        _first_line(work, records.journal(work), "DONE")
    except OSError as e:
        LOG.warning(f"DONE couldn't be written to JOURNAL.md: {e!r}")
        return True
    return False


def _not_done(work: Path, lines: list[str], why: str) -> None:
    _first_line(work, lines, f"NOT DONE: {why}")


def _first_line(work: Path, lines: list[str], text: str) -> None:
    """JOURNAL.md with `text` as its first line, in place of a DONE or NOT DONE line. One over records.JOURNAL_MAX
    was never read whole: rewriting it from `lines` would cut it, so that raises OSError."""
    try:
        size = os.lstat(work / "JOURNAL.md").st_size
    except FileNotFoundError:
        size = 0
    if size > records.JOURNAL_MAX:
        raise OSError(f"JOURNAL.md is {size} bytes, over {records.JOURNAL_MAX}: harmonify doesn't rewrite it")
    if lines and re.match(r"(NOT )?DONE\b", lines[0]):
        lines[0] = text
    else:
        lines.insert(0, text)
    files.replace_beneath(work, "JOURNAL.md", ("\n".join(lines) + "\n").encode("utf-8"))  # never through a link


def _sessions(run: Run, m: Migration, model: str, agent: tuple[int, str, str], serial: str, current: list,
              source: str, state: State | None = None, phones: Phones | None = None,
              relay: Relay | None = None, backend: Backend | None = None, effort: str = "",
              progress: endings.Progress | None = None, inventory: Inventory | None = None,
              steps: Steps | None = None) -> tuple[str, str]:
    try:
        # positional: checks replace the loop with a stand-in taking (…, state, *rest)
        return _session_loop(run, m, model, agent, serial, current, source, state, phones, relay, backend, effort,
                             progress, inventory, *([steps] if steps is not None else []))
    finally:  # a DONE written in the last session is checked too, so a resumed run doesn't stop on it at once
        if state is not None:  # one step at a time on the screen: the stop and the report come next
            state.heard_all(stopping=True)
        # never while a session (stopped by a signal, not yet ended) may still write the journal; the interactive
        # mode leaves JOURNAL.md as the migration wrote it
        if not current and steps is None:
            with contextlib.suppress(OSError):
                _done(m)


def _session_loop(run: Run, m: Migration, model: str, agent: tuple[int, str, str], serial: str, current: list,
                  source: str, state: State | None = None, phones: Phones | None = None,
                  relay: Relay | None = None, backend: Backend | None = None, effort: str = "",
                  progress: endings.Progress | None = None, inventory: Inventory | None = None,
                  steps: Steps | None = None) -> tuple[str, str]:
    """Rounds until JOURNAL.md says DONE or `endings.Progress` ends the run. No cap: a hung round is ended and a new
    one starts; a usage limit or a lost network waits first. `current` holds [n, start time, stream thread, log feed]
    while round n runs, so the stop can end it. In the interactive fix mode (`steps`) each round is the customer's
    next step and none counts toward no-progress or a crash loop."""
    work, logs, state = m.work, m.sessions, state or State(m)
    backend = backend or ai.get("claude")
    effort = effort or run_settings(m)[1]
    login = backend.login_kind(m)
    state.activity.backend = backend
    if phones is None:
        phones = Phones(serial, source)
        phones.m, phones.state = m, state
    installed_on = phones.source  # where the run start installed the original app
    first = True  # a failure at the start is tried again before round 2, not straight away
    url = backend.api_url(login)  # the host the session talks to
    progress, waited, last_error, event, proxy_state = progress or endings.Progress(), "", "", "", ""
    assume_done = False
    pending_end: tuple[str, int] | None = None  # (rule, round) of a no-progress held for the loop top
    tried: set[str] = set()  # what the customer wrote that a no-progress end gave way to, each once
    state.heard = False  # rounds again (after a final build that failed): what is typed has one to go to
    if steps is not None:
        steps.recover()
    while True:
        job = None
        if steps is not None:
            _took_signing_problem(relay, phones)  # its pause comes with the next step's phones
            if (job := steps.next(wait=False)) is None and not steps.leaving.is_set():
                with pause.answering(m, "your-turn", {}):  # status says so, and the time counts as waiting
                    job = steps.next()
            if job is None:
                try:
                    steps.close()
                except OSError as e:  # a try's half change couldn't be taken back: nothing is built or delivered
                    LOG.error(f"a cut-off step's change couldn't be taken back: {e!r}")
                    return "stopped", t("issues.end.not_taken_back")  # the end screen says it
                return "done", ""
            state.before = records.round_seconds(records.with_unended(m, records.read(m)))  # each step its own time
        # a signing problem the last session met (even one that ended at once) pauses before DONE or a new session;
        # assume_done: harmonify's DONE couldn't be written last round, so this one check takes it as written
        elif not _signing_beats_done(m, relay, phones) and (
                _done(m) or assume_done and not template_values_left(m.work / "migrated")):
            if state.heard_all():  # nothing they wrote in this moment is left behind: they can write no more
                progress.held = pending_end is not None
                return "done", ""
            _done(m)  # turned back into NOT DONE, with what they wrote as the reason
        # the round harmonify wrote DONE in ended the run's counts, and the DONE was refused: no-progress now
        if pending_end is not None:
            if state.heard_all(tried):
                records.append(m, "no-progress", rule=pending_end[0], n=pending_end[1])
                return "no-progress", ""
            tried |= {x.key for x in talk.waiting(m)}  # refused for what the customer wrote: its round first (below)
            pending_end = None
        assume_done = False
        phones.ensure()  # a device gone in the round before, or never there: waited for (a pause)
        inspection.recover(m)  # a code check killed before this round: its copy, and the list it may have changed
        if state.steps["migrating"].status != "now":
            state.begin("migrating")
        # the feature list settles before any of the round's setup (its env, prepare, files, phones): no list pass
        # runs beside a round's, which on older Windows would relabel the round's folders under it
        if inventory is not None:
            inventory.wait(state)
            if inventory.run_end is not None:  # what a round's start or end stops on: the run stops, as on a round's own
                return inventory.run_end
            # what the customer's app already has: closed before any round, never by a fix run
            if own_project.skips(ai.record(m)) and fix.active(m) is None:
                inspection.skip_existing(m, inventory, state)
            state.activity.set("round")
        # the proxy and its login are read again each session (a laptop moved into the office uses the office proxy),
        # and masked before anything below starts the emulator with it
        network.forget()
        # the tool's and the agent's commands' temp files (the env names it): off the shared /tmp, deleted after. Made
        # before the env, whose launcher makes the round's box (a macOS box seeds its temp folder then)
        _drop_tmp(work)
        files.make_beneath(work, ".harmonify/tmp")
        env = backend.env(m, "migrate") | backend.effort_env(effort)
        if (pair := network.secrets()) is not None:  # a login given or found since the start is masked too
            masking.active().pair(*pair, "secret.what.proxy", "proxy")
        # another Android device, or a wait on one (the same phone back may have lost the app): the original app
        # there first; a device-side failure is tried again here, once, not in the pass right after it
        if phones.source != installed_on or phones.recheck or (phones.retry and not first):
            _original(run, m, agent, phones, state, switched=True)
            installed_on = phones.source
        first = False
        if relay is not None and relay.serial != phones.hm:  # another HarmonyOS phone: the relay installs there
            relay.serial, relay.lock_path = phones.hm, hm_lock(phones.hm)
        if _disk_low(m, state):
            return "disk-full", ""
        if relay is not None and phones.sign is not None and phones.sign.signer is not None:  # new signing files
            relay.signer, relay.choice = phones.sign.signer, phones.sign.choice
        n = records.last_round(m) + 1
        before, closed_before, rechecked_before = endings.snapshot(m), _counted_ever(m), fix.rechecked(m)
        resources_before = _resources_open(m)
        # a check that refuses (Codex updated, or its settings changed during the run) ends the run
        try:
            prepare_round(m, backend, state, url, f"wait:{n}")
        except config.ConfigError as e:
            return "codex-check", check_text(e)
        streamlog = StreamLog(backend)
        streamlog.connect_ms, streamlog.connect_host = network.connect_ms(url), urlsplit(url).hostname or ""
        mailbox = relay.mailbox if relay is not None else None
        package = _source_package(m, phones.source)
        ios = phones.ios
        if ios is not None:  # WebDriverAgent started again if it ended, before the values name its port
            from harmonify.ios import device

            try:
                device.again(run, m, ios)  # type: ignore[arg-type]
            except (config.ConfigError, OSError, subprocess.SubprocessError) as e:
                # as at the run's start: a round on the dead port has no original to compare with
                return "error", _ios_failed(m, e, first=False)
        platform = source_platform.recorded(m) or "android"
        values = write_agent_files(work, agent, phones.hm, source_device=phones.source, data=m.data,
                                   mailbox=mailbox.folder if mailbox is not None else None,
                                   proxy_file=_proxy_file(m) if backend.driver == "codex" else None,
                                   source_package=package, platform=platform,
                                   wda_port=ios.port if ios is not None else None,  # type: ignore[attr-defined]
                                   simulator_display=ios.display if ios is not None else "",  # type: ignore[attr-defined]
                                   ios_device=ios.kind if ios is not None else "",  # type: ignore[attr-defined]
                                   original=bool(package))  # "": harmonify installed no original this run
        if mailbox is not None:  # a forwarded command runs outside the sandbox: the TCP relay, as Claude's commands
            mailbox.env = system_env.allowed() | {k: v for k, v in values.items() if k != "HARMONIFY_MAILBOX"} | {
                "HARMONIFY_RELAY": f"{agent[0]} {agent[1]}"}
        # positional: tests fake it. An iOS original without its Simulator (source code only) needs no adb either
        _before_session(run, phones.source, phones.run_tag, state.activity, platform == "android")
        if phones.run_tag == "":  # no fresh run-start: a phone missed at the start still loses an older run's mark
            phones.mark()
        phones.keep_awake()  # again each round, and on a phone switched to
        phones.screens()  # woken and unlocked; a PIN or blocked taps waits here
        if relay is not None:  # what the last session reported: a PIN or blocked taps was looked at anew above;
            _user_only(relay, phones, _drained(relay.events))  # an app in the way or a full phone can't be
        # left while this step was got ready (it stays asked for), or the step was cancelled or its issue removed
        # meanwhile: no session starts for it, no permission is read for it, and the screen claims no step
        if steps is not None and (steps.leaving.is_set() or job not in interactive.issues.jobs(steps.found())):
            state.activity.idle()
            continue
        # the apps' permissions, set back at the round's end; what the last one couldn't set back is said first
        note = phones.round_start({"harmonyos": agent[2], "android": package})
        state.activity.set("round")
        said = None
        if steps is not None and job is not None:
            if not steps.begin(job, n):  # the project's copy, ISSUE.md and the step's record; False: cancelled
                phones.round_end()  # meanwhile, so nothing starts and the permissions just read are set back
                state.activity.idle()
                continue
            # the customer's standing wishes from the migration hold in a fix too, with what still waited
            handed = talk.waiting(m)
            cmd = backend.command(m, model, effort, note=f"{talk.note(m, handed)} {note}".strip(), unit=f"session{n}",
                                  prompt=interactive.PROMPT)
            if backend.takes_messages(m):  # what they type in the issue while its step runs reaches it
                cmd, said = backend.talk(cmd)
                env = env | said.env
        else:
            # what the customer says while it works: the session's input stays open for it where its AI
            # tool can; where it can't, what waits comes with this round's start
            open_ = backend.takes_messages(m)
            handed = [] if open_ else talk.waiting(m)
            cmd = backend.command(m, model, effort, note=f"{talk.note(m, handed)} {note}".strip(), unit=f"session{n}")
            if open_:
                cmd, said = backend.talk(cmd)
                env = env | said.env
        state.talks = said is not None
        try:  # a dead route ends the run here, not after a round of failures (the run's end sets the phones back)
            backend.check_commands(m, "migrate", env)
        except config.ConfigError as e:
            return "codex-check", check_text(e)
        t0 = time.time()
        streamlog.began = time.monotonic()  # the work before (an emulator boot, a PIN wait) isn't the round's
        streamlog.quiet_since = streamlog.began  # nor its quiet
        # never through a link planted under the next session's name
        out = os.fdopen(files.open_in(logs, f"{n}.jsonl", os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "wb")
        current[:] = [n, t0, None, streamlog]
        LOG.info(f"session {n} start")
        try:
            # a pipe, copied by harmonify: a killed harmonify closes it, and the session's next write ends it
            p = run.start(f"session{n}", cmd, cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL if said is None else subprocess.PIPE)
        except BaseException:
            out.close()
            raise
        session_started(m, backend, "round", logs / f"{n}.jsonl", n=n)
        talk.given(m, n, handed)  # with the session running: its prompt names the file that holds them
        line = talk.Line(m, n, said, p.stdin, job.issue if job is not None else "") if said is not None else None  # type: ignore[arg-type]
        reader = threading.Thread(target=_copy_stream, daemon=True, name=f"session{n}-stream",
                                  args=(p.stdout, out, streamlog.feed, state.activity, line.hear if line else None),
                                  kwargs={"keep": backend.saved})
        reader.start()
        current[2] = reader
        if line is not None:
            line.start()
        state.attach(streamlog)
        try:
            code = _wait_session(p, phones, relay, low=lambda: _disk_low(m, state),
                                 refused=backend.round_refusal,
                                 stalled=StallCheck(streamlog, lambda: network.reachable(url)),
                                 cut=steps.cut.is_set if steps is not None else lambda: False)
        finally:  # a stop too: nothing more is written to a session that is ending
            state.detach()
            if line is not None:
                line.close()
        state.talks = False
        notice = streamlog.notice  # the tool's own words when the stall was seen
        end = _end_session(run, m, n, t0, code, reader, streamlog, backend)
        state.activity.over()  # also one that said no end: the screen claims no wait for it
        current.clear()  # ended: the stop never ends (and records) it again
        phones.round_end()  # what the AI left changed on a phone, set back before anything waits
        state.recount()
        if state.billing:
            state.recost()
        if code == "refused":  # a requirement made the AI tool fall back from what harmonify asked: no crash loop
            return "codex-check", backend.round_refusal()
        seen: list[str] = []

        def reach() -> bool:
            seen.append(network.state(url))
            return seen[-1] in network.REACHABLE

        ending, info = endings.classify(logs / f"{n}.jsonl", code, end, reach, backend)
        if code in ("network", "retrying"):
            info = {"text": notice, "fix": ""}
        if code == "retrying":  # the host reached: a proxy that starts asking for a login waits for it, as below
            reach()
        if ending == "crash" and backend.driver == "codex" and (field := _refused_setting(logs / f"{n}.jsonl", backend)):
            return "codex-config", field  # this Codex doesn't know a setting harmonify writes: never a crash loop
        if ending in ("normal", "crash") and (failure := backend.round_failure()):
            return "codex-check", failure  # the tool couldn't run any of the agent's tools: never a "no change" round
        # a proxy that refuses the login, or starts asking for one, waits for it and never counts
        if ending == "crash" and seen[-1:] in (["login_refused"], ["login_needed"]):
            proxy_state, ending = seen[-1], "proxy-login"
        ending = account_ending(ending, backend, login)  # type: ignore[assignment]
        late = _signing_beats_done(m, relay, phones)  # before any ending can count a DONE
        # a fix run's check again of a working row changes no row, yet it is the work left (harmonify.migration.fix)
        changed = endings.snapshot(m) != before or fix.rechecked(m) != rechecked_before
        LOG.info(f"round {n} ended: {ending}, {'changed' if changed else 'no change'}"
                 + (f": {info['text']}" if info.get("text") else ""), extra={"cut": 400})
        # a crash loop's last error: a hung round has none, so the streak's last crash says it
        last_error = "" if changed else str(info.get("text") or last_error)
        # the disk went low after the last poll: never "no progress"; an account stop still says what it is
        if code != "disk" and ending not in (*endings.STOPS, "plan-limit") and _disk_low(m, state):
            code, ending = "disk", "paused"
        if steps is not None:
            if steps.current is not None:
                steps.end(n, ending, str(info.get("text") or ""))
            state.end("migrating")
            state.recount()
            if ending in (*endings.STOPS, "plan-limit"):  # the account: only the customer can get past it
                return ending, str(info.get("text") or "").replace("\n", " ")
            if code == "disk":
                return "disk-full", ""
            if late and ending in interactive.WAITS:
                phones.ensure()
            if ending != waited:
                event = f"wait:{n}"
            _wait_after(m, ending, info, state, event, url, waited, proxy_state)
            waited = ending
            continue
        # a round that settles the source's resources made progress too
        settled = max(0, resources_before - _resources_open(m))
        first_closes = len(_counted_ever(m) - closed_before) + settled
        reason = progress.after(ending, changed or settled > 0, first_closes, _list_settled(m))
        # every feature row closed after a normal round: harmonify writes DONE, and the loop top decides (a final
        # build or signing problem still gives the AI a round). The round still counts: a no-progress it ends with
        # waits for the loop top, where a DONE accepted wins (a DONE refused for good can't loop forever)
        blocker = _finish_blocker(m)
        if ending == "normal" and blocker.startswith(fix.CHECK_AGAIN):  # a fix run's last step: the AI reads it first
            with contextlib.suppress(OSError):
                _not_done(work, records.journal(work), blocker)
        if ending == "normal" and not blocker:
            assume_done = _write_done(work)
            if reason == "no-progress":
                pending_end = (progress.rule, n)
            waited = ending
            continue
        # what the customer wrote meanwhile gets its round first, each message once: it may be what was missing
        if reason == "no-progress" and not state.heard_all(tried):
            tried |= {x.key for x in talk.waiting(m)}
            waited = ending
            continue
        if reason is not None:
            if reason == "no-progress":
                records.append(m, "no-progress", rule=progress.rule, n=n)
            text = last_error if reason == "crash-loop" else str(info.get("text") or "")
            return reason, text.replace("\n", " ")  # uncut: _record_end cuts after masking
        if code == "disk":  # ended as paused: no count moved
            return "disk-full", ""
        retry = progress.crash_wait(ending)
        waits = retry or ending in ("usage-limit", "network", "ai-busy", "proxy-login")
        # a DONE just before a wait: never waits (a signing problem first)
        if waits and not late and _done(m) and state.heard_all():
            return "done", ""
        if late and waits:  # fixed while the wait goes on, not after it
            phones.ensure()  # the signing pause, or the phone wait a phone outside the profile became
        if ending != waited or changed:  # a wait right after one of the same cause, with no change between: one
            event = f"wait:{n}"  # event for the user (the AI tool still limited, the network still away)
        _wait_after(m, ending, info, state, event, url, waited, proxy_state, retry)
        waited = ending


def _wait_after(m: Migration, ending: str, info: dict, state: State, event: str, url: str, waited: str,
                proxy_state: str, crash_wait: int = 0) -> None:
    """The wait a round's `ending` asks for before the next one: a usage limit's reset, the network or the AI
    service back, the proxy's login, `crash_wait` seconds after a counted crash. None for any other ending."""
    if crash_wait:  # the AI tool's own words say why it stopped: masked before the cut, as the run's end does
        text = ending_text("crash", " ".join(masking.active().text(str(info.get("text") or "")).split()))
        tries = {"attempts": info["attempts"]} if info.get("attempts") else {}
        pause.wait(m, "retry", {"text": text, **tries}, lambda: True, (crash_wait,), state, event=event)
    elif ending == "usage-limit":
        _wait_usage_limit(m, info.get("resets_at"), state, event)
    elif ending in ("network", "ai-busy"):
        # the first wait checks at growing gaps; while the network stays away, a round every 5 minutes
        gaps = NETWORK_GAPS[-1:] if waited == ending else NETWORK_GAPS
        pause.wait(m, ending, {}, lambda: network.reachable(url), gaps, state, event=event)
    elif ending == "proxy-login":
        _wait_proxy_login(m, url, state, event, needed=proxy_state == "login_needed")


def prepare_round(m: Migration, backend: Backend, state: State | None, url: str, event: str,
                  kind: Kind = "migrate") -> None:
    """Before every session: the sandbox, the agent's tool for `kind`, then the backend's own checks. An AI tool
    that doesn't answer a check in time is silence, never a refusal: the run waits, then checks again."""
    ai.box_ready(m, kind, backend.driver)  # no sandbox, no run
    if tool := system_env.TOOLS.get(kind):
        folder = system_env.tools_dir()
        if not any((folder / (tool + end)).is_file() for end in ("", ".exe")):
            from harmonify import update

            raise config.ConfigError.keyed("agent.tool_missing", tool=tool, folder=str(folder), line=update.repair_line())
    gaps = NETWORK_GAPS
    while True:
        try:
            return backend.prepare_round(m, kind)
        except config.ConfigError as e:
            if e.key != "ai.check_timeout" or kind == "inventory":
                raise
            LOG.warning(f"round checks: {e.code}")
        cause = "ai-busy" if network.reachable(url) else "network"
        pause.wait(m, cause, {}, lambda: network.reachable(url), gaps, state, event=event)
        gaps = NETWORK_GAPS[-1:]


def _refused_setting(stream: Path, backend: Backend) -> str:
    """The setting a sandboxed AI tool refused to load ("unknown configuration field"), from its own stderr lines in
    the round's stream; "" when it refused none."""
    from harmonify.ai.codex import errors as codex_errors

    for ev in endings.events(stream, backend):
        if isinstance(ev, Stderr) and (hit := codex_errors.CONFIG.search(ev.text)):
            return hit[1]
    return ""


def _signing_beats_done(m: Migration, relay: Relay | None, phones: Phones) -> bool:
    """True when a signing problem is pending; a DONE then becomes NOT DONE, so no ending counts the run as done
    while the app couldn't be installed."""
    _took_signing_problem(relay, phones)
    if phones.sign is None or (trouble := phones.sign.trouble) is None:
        return False
    _signing_not_done(m, trouble)
    return True


def _signing_not_done(m: Migration, trouble: signing.Trouble) -> None:
    """A failed write (a full disk) is logged, never raised: the next check and the stop try again."""
    if not records.journal_says_done(lines := records.journal(m.work)):
        return
    try:
        _not_done(m.work, lines, f"installing on the phone met a signing problem ({trouble.problem}); once it is "
                                 "fixed, install the app and check it on the phone again")
    except OSError as e:
        LOG.warning(f"DONE not refused for signing problem {trouble.problem}: {e}")
        return
    LOG.warning(f"DONE refused: signing problem {trouble.problem} pending")


def _took_signing_problem(relay: Relay | None, phones: Phones) -> bool:
    """Moves the relay's signing problem to the run's signing state (its pause comes before the next round)."""
    if relay is None or (trouble := relay.signing_problem) is None:
        return False
    relay.signing_problem = None
    if phones.sign is None:  # nothing checks signing here (a check's stand-in)
        return False
    phones.sign = phones.sign._replace(trouble=trouble)
    return True


def _wait_proxy_login(m: Migration, url: str, state: State, event: str = "", needed: bool = False) -> None:
    """Until the proxy accepts a login given in another window, checked every minute. `needed`: it asks for one
    and none is saved for it."""
    p = network.proxy()

    def accepted() -> bool:
        network.forget()
        return network.state(url) not in ("login_refused", "login_needed")

    params: dict[str, object] = {"host": p.hostport() if isinstance(p, network.Proxy) else "?"}
    pause.wait(m, "proxy-login", params | ({"needed": True} if needed else {}), accepted, itertools.repeat(60),
               state, event=event)


def _wait_session(p: subprocess.Popen, phones: Phones, relay: Relay | None = None, *,
                  low: Callable[[], bool] = lambda: False, refused: Callable[[], str] = lambda: "",
                  stalled: Callable[[], str] = lambda: "", cut: Callable[[], bool] = lambda: False) -> int | str:
    """The session's exit code, or the word for why harmonify ended it: "paused" (a device gone or a signing
    problem), "disk", "refused", "network", "retrying", "stopped" (the customer ended the step) or "timeout"."""
    end, steps = time.monotonic() + SESSION_SECONDS, 0
    while True:
        try:
            return system.wait(p, min(WAIT_STEP, max(end - time.monotonic(), 0)))
        except subprocess.TimeoutExpired:
            steps += 1
            if cut():
                return "stopped"
            if refused():
                return "refused"
            if word := stalled():
                return word
            if _took_signing_problem(relay, phones):
                return "paused"
            if relay is not None and not relay.events.empty():  # a PIN, blocked taps, an app in the way, a full
                return "paused"  # phone: the round start drains and pauses for it
            if phones.tick():
                return "paused"
            if steps % DISK_EVERY == 0 and low():
                return "disk"
            if time.monotonic() >= end:  # the hang guard
                return "timeout"


def _drained(events: queue.SimpleQueue) -> list[tuple[str, dict]]:
    found = []
    with contextlib.suppress(queue.Empty):
        while True:
            found.append(events.get_nowait())
    return found


def _user_only(relay: Relay, phones: Phones, events: list[tuple[str, dict]]) -> None:
    """The agent's installs only the user can get past, each phone and cause once (the agent may have tried twice):
    an app harmonify didn't install waits in the replace pause, whose offer replaces it with the newest build; a full
    phone in the storage pause, which installs that build again at growing gaps."""
    for cause, params in {(c, str(p.get("serial"))): (c, p) for c, p in events}.values():
        if params.get("serial") != phones.hm:  # a phone the run no longer uses: its next install tells anew
            continue
        if cause == "replace":
            phones.replace_pause("harmonyos", str(params["serial"]), str(params["app"]), relay.install_now)
        elif cause == "storage":
            phones.storage_pause("harmonyos", str(params["serial"]), str(params.get("size", "?")),
                                 lambda: relay.install_now().why != "storage")


def disks(migrations: Path) -> list[Path]:
    """The folders on the disks a run writes to, the migrations folder first (it names a disk they share): the tool
    folder, and the home folder, which holds the build tools' homes (~/.hvigor, ~/.ohpm, ~/.gradle). Not the temp
    folder: harmonify writes only KBs there (the sessions' temp folder is inside the migration), and a RAM-disk /tmp
    of half the memory could never hold the floor."""
    from harmonify import toolchain  # not at import: hmfy imports this module's neighbours

    try:
        tools = [toolchain.tools_path()]
    except config.ConfigError:  # a broken config.json or a relative tools_dir: doctor says so
        tools = []
    return [migrations, *tools, Path.home()]


def _disk_low(m: Migration, state: State) -> bool:
    """A disk the run writes to has less than 5 GB free: kept in `state.disk` for the run's end, and logged."""
    if not (low := disk.low(disks(m.folder.parent))):
        return False
    path, free = low[0]
    state.disk = {"path": str(path), "free": free}
    LOG.warning(f"the disk of {path} has {free / 1e9:.1f} GB free, under {disk.NEED / 1e9:.0f} GB: the run stops")
    return True


def _wait_usage_limit(m: Migration, resets_at: object, state: State, event: str = "") -> None:
    """Until the reset plus a margin; a reset already past waits the margin, a missing one NO_RESET. The screen
    shows the reset, or for those two harmonify's next try (never as the reset)."""
    now = time.time()
    reset = float(resets_at) if isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool) else None
    if reset is not None and not (math.isfinite(reset) and reset < now + 8 * 86400):  # a weekly limit at most
        reset = None
    seconds = reset - now + RESET_MARGIN if reset is not None and reset > now else \
        RESET_MARGIN if reset is not None else NO_RESET
    # by the AI's name only with its reset: without one it may be a service of the user's own refusing
    params = {"resets": reset, "ai": state.activity.backend.shown} if reset is not None and reset > now else \
        {"retry": now + seconds}
    pause.wait(m, "usage-limit", params, lambda: True, [seconds], state, event=event)

