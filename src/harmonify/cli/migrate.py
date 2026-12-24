"""harmonify migrate <Android project folder> [--apk FILE] [--continue] [--ai AI] | <NAME> [--ai AI]: starts a
migration, or continues one. harmonify chat <NAME> [--ai AI] (harmonify.cli.chat) runs through here too: a finished
or stopped one works on its open feature rows again (harmonify.migration.fix), or the customer works through a
finished one's issues with the AI on a screen of their own (cli.issues_screen), which a finished migration also
offers when it is opened and when it ends; with --ai, a continued one runs on that AI from now on.

The start order (each step before the next): the arguments, the terminal, the elevation refusal, the setup gate, the
shared lock, settled settings, the input (a migration, a project folder, a .zip, or a name), the rules with the
consent for the decided migration's provider before any rule question or delete, doctor's blocking checks, the
signing load with the danger question and then the acknowledgement, create or open, the index and its duplicate
refusal, then the live screen and, under it, the run (agent_loop.run); the end screen is printed after it.
Nothing visible is made before the migration is created; a .zip is unpacked into the new migration's hidden .setup
folder, which every other way out deletes again."""

from __future__ import annotations

import contextlib
import itertools
import math
import os
import shutil
import signal
import stat
import sys
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator, Sequence
from typing import NamedTuple
from dataclasses import replace
from pathlib import Path

from harmonify import config, consent, doctor, masking, messages, setup, signing, terminal, toolchain
from harmonify.android import apk as apk_file
from harmonify.android import project as android
from harmonify.android import build, needs, repos, withhold
from harmonify.android import given as android_given
from harmonify.ios import build as ios_build
from harmonify.ios import given as ios_given
from harmonify.ios import project as ios_project
from harmonify.android.project import Project, Variant
from harmonify.cli import clear_offer, issues_screen
from harmonify.cli import doctor as doctor_cli
from harmonify.cli import drop_dead_streams
from harmonify.cli.live import _footer, frame, turns
from harmonify.cli import migrations
from harmonify.cli import signing_flow
from harmonify.cli import setup as setup_cli
from harmonify.cli import start as start_questions
from harmonify.messages import t
from harmonify.ai import backend as ai_backend
from harmonify.migration import (agent_loop, attention, features, finish, fix, in_place, index, interactive, issues,
                                 layout, needs_you, own_project, pause, phones, project_signing, records, rules,
                                 scaffold, secrets,
                                 source_platform, translation)
from harmonify.migration import log as migration_log
from harmonify.migration.activity import Paused, State, Step, so_far
from harmonify.migration.index import Entry
from harmonify.migration.layout import Migration
from harmonify.migration.secrets import Account
from harmonify.system import disk, files, host, network, notify, power, secret_store
from harmonify.toolchain import android_sdk, bundletool, huawei, java, temurin, xcode
from harmonify.terminal import blocks, screen



class Apk(NamedTuple):
    """What --apk gives: the original app ready built."""
    path: Path
    app_id: str  # an APK's app ID, an iOS app's bundle ID; "" for neither
    kind: str = "android"  # "ios" for an iOS app; "" for neither, refused once the project's kind is known
    platform: str = ""  # an iOS app's: ios_given.DEVICE or SIMULATOR


Own = tuple[Path, str, bool]  # --into's HarmonyOS project, its own bundle name, and --skip-existing
# how a run ended -> migrate's exit code; a done one (no more progress too) and an old run's end reasons are 0
EXIT = {"done": 0, "stopped": 130, "interrupted": 130, "error": 1, "crash-loop": 1, "logged-out": 1, "plan-limit": 1,
        "key-refused": 1, "credit": 1, "model-unavailable": 1, "disk-full": 1, "codex-check": 1, "codex-config": 1,
        "finish-failed": 1}
# what _run runs: the migration, its record, the signing files, the continue's prepare, the test accounts; whether
# an --apk is saved first, so the original app is there to match a phone for; whether this run builds the Android app,
# as a continue's start decided (None: the record says); what a run stopped in its finish still has to do
Start = tuple[Migration, dict[str, object], signing.Ready, Callable[[], list[str]] | None, list[Account], bool,
              bool | None, finish.Pending | None]
AWAKE_WHY = "A migration is running"  # the OS shows it beside harmonify in its list of sleep locks
_ran = ""  # this migrate's command as typed, quoted: what a declined consent says to run again
_took: dict[str, float] = {}  # seconds this migrate spent on the steps before the screen: "checked", "copied"
INTERACTIVE = "interactive"  # `fixing`'s value for the interactive fix mode; True: the automatic fix
CHAT = "chat"  # `harmonify chat`: the interactive mode on a finished migration, the automatic fix's question before


class _BadOption(Exception):
    pass


def _parse(args: list[str]) -> tuple[list[str], str | None, bool, str | None, str | None, bool] | None:
    """(positional arguments, --app value, --continue, --ai value, --into value, --skip-existing); None for a usage
    error. _BadOption for an option it doesn't know."""
    positional: list[str] = []
    apk: str | None = None
    ai: str | None = None
    into: str | None = None
    cont = skip_existing = False
    rest = iter(args)
    for a in rest:
        if a == "--continue":
            cont = True
        elif a == "--skip-existing":  # with --into: don't try on the phones what a code check finds in the app
            skip_existing = True
        elif a in ("--fix", "--fix-interactive"):  # said once, with the command that took their place
            raise config.ConfigError.keyed("migrate.fix_moved", option=a)
        elif a in ("--app", "--apk") or a.startswith(("--app=", "--apk=")):  # --apk: the older name, kept working
            value = next(rest, None) if "=" not in a else a.split("=", 1)[1]
            if apk is not None or not value:
                return None
            apk = value
        elif a == "--ai" or a.startswith("--ai="):  # the AI of one new migration
            value = next(rest, None) if a == "--ai" else a.removeprefix("--ai=")
            if ai is not None or not value:
                return None
            ai = value
        elif a == "--into" or a.startswith("--into="):  # the customer's own HarmonyOS project to add to
            value = next(rest, None) if a == "--into" else a.removeprefix("--into=")
            if into is not None or not value:
                return None
            into = value
        elif a.startswith("-") and len(a) > 1:
            raise _BadOption(a)
        else:
            positional.append(a)
    return positional, apk, cont, ai, into, skip_existing


def _usage(chat: bool = False) -> int:
    print(t("chat.usage" if chat else "migrate.usage"), file=sys.stderr)
    return 2


def run(args: list[str], chat: bool = False) -> int:
    """`chat`: `harmonify chat`, which takes a migration and --ai only."""
    try:
        parsed = _parse(args)
    except _BadOption as e:
        blocks.say(t("migrate.bad_option", option=e.args[0]), err=True)
        return _usage(chat)
    if parsed is None:
        return _usage(chat)
    positional, apk, cont, ai, into, skip_existing = parsed
    if any(a == "--apk" or a.startswith("--apk=") for a in args):
        blocks.say(t("migrate.apk_renamed"))
    if chat and (apk or cont or into or skip_existing or len(positional) != 1):
        return _usage(chat)
    if skip_existing and into is None:
        blocks.say(t("migrate.skip_existing_into"), err=True)
        return 2
    if ai is not None and ai not in ai_backend.AVAILABLE:  # the AIs that have a backend
        blocks.say(t("migrate.bad_ai", choices=", ".join(ai_backend.AVAILABLE)), err=True)
        return 2
    if positional and not positional[0].strip():  # "": would match every migration
        return _usage(chat)
    if not positional:  # its two forms, then the unfinished migrations' continue commands
        print("\n".join([t("migrate.usage"), *([""] + block if (block := migrations.unfinished()) else [])]),
              file=sys.stderr)
        return 2
    if len(positional) > 1:
        if joined := terminal.joined_path(positional):
            blocks.say(t("term.split_path", path=joined), err=True)
            return 2
        return _usage()
    global _ran
    _ran = " ".join(["harmonify", "chat" if chat else "migrate", *map(host.shell_quote, args)])
    terminal.require_terminal("chat" if chat else "migrate")
    if setup_cli.refuse_elevated():  # before the shared lock, which setup takes itself
        return 1
    if (refused := _no_box(ai)) is not None:  # no sandbox, no run: nothing starts without it
        return refused
    # A continue with only its finish left gates only the setup steps it needs.
    only = None if apk or ai or chat or into else _finish_steps(positional[0])
    _ios_elsewhere(terminal.clean_path(positional[0]))  # before setup: nothing to set up for an app it can't run
    if not setup.gate(_ran, only=only):
        return 1
    _took.clear()
    arg = terminal.clean_path(positional[0])
    shown = Path(os.path.realpath(arg)).name if os.path.exists(arg) else arg
    before = {s: signal.getsignal(s) for s in agent_loop.SIGNALS}  # SIGHUP: POSIX only
    for s, handler in before.items():  # a closed window or a kill: as Ctrl+C, the .setup folder is deleted on the way
        if s != signal.SIGINT and handler != signal.SIG_IGN:  # out (only SIGKILL leaves one); nohup keeps SIGHUP
            signal.signal(s, _interrupted)  # ignored
    try:
        with index.shared(f"migrate {shown}"):
            config.settled()  # a config change in progress lands before any setting is read
            _ring_on_questions(shown)
            return _start(arg, apk, cont, ai, CHAT if chat else False, into, skip_existing)
    finally:  # the run sets its own handlers; this restores the caller's (tests run in one process)
        terminal.asked = None
        for s, handler in before.items():
            signal.signal(s, handler)


def _ios_elsewhere(arg: str) -> None:
    """Refuses a project folder or zip holding only an iOS app where iOS apps can't migrate, before anything
    runs. A migration folder or a name is left to _start."""
    given = _app_folder(Path(arg))
    if source_platform.ios_host():
        return
    if given.suffix.lower() == ".zip" and given.is_file():  # a regular file: a FIFO would hang the read
        if source_platform.zip_ios_only(given):
            raise config.ConfigError.keyed("migrate.ios_macos_only", path=given)
        return
    if not given.is_dir() or _inside_migration(given) is not None:
        return
    try:
        apps = source_platform.found(given)
    except config.ConfigError as e:  # _start says it, after setup; but not several iOS apps (a Flutter app
        if e.key == "migrate.several_ios":  # without android/ too): none can migrate here
            raise config.ConfigError.keyed("migrate.ios_macos_only", path=given) from None
        if e.key == "migrate.no_app_module":  # a KMP library holding sample-ios/: no app at all
            raise
        return
    if apps.keys() == {"ios"}:
        raise config.ConfigError.keyed("migrate.ios_macos_only", path=given)


def _holds(workspace: Path, project: Path) -> bool:
    """`workspace` lists `project` (CocoaPods' App.xcworkspace holds App.xcodeproj and Pods): Xcode reads the
    workspace for it."""
    try:
        listed = (workspace / "contents.xcworkspacedata").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return workspace.suffix == ".xcworkspace" and any(f'{c}{project.name}"' in listed for c in ":/")  # group:App.xcodeproj"


def _named_marker(marker: Path, named: Path) -> bool:
    """`named`, the Xcode file the user gave, is the iOS app rather than `marker`, the one found first beside it: not
    the same, and not a project the workspace found holds."""
    return named.parent == marker.parent and named != marker and named.suffix in (".xcodeproj", ".xcworkspace") \
        and not _holds(marker, named)


def _app_folder(given: Path) -> Path:
    """`given` made absolute; Xcode's file named (MyApp.xcodeproj, a folder): the folder holding it is the app."""
    given = Path(os.path.abspath(given))
    return given.parent if given.suffix in (".xcodeproj", ".xcworkspace") and given.is_dir() else given


def _finish_steps(arg: str) -> tuple[int, ...] | None:
    """The setup steps needed by a named migration's finish. A pending code check uses the recorded AI, checked in
    `_opened`. An existing path that isn't a migration folder follows the project selection path and full gate."""
    arg = terminal.clean_path(arg)
    if not config.config_path().is_dir():
        return None
    try:
        with index.shared("harmonify migrate"):
            if os.path.exists(arg):
                m, _ = layout.open(Path(arg))
                left = [finish.pending(m)]
            else:
                left = [finish.pending(Migration(e.folder)) for e in _named_matches(arg)]
    except (config.ConfigError, OSError):
        return None
    if not left or None in left:
        return None
    if all(p.step == "check" for p in left if p):
        return ()
    return (*doctor.INSTALL_STEPS, 10) if any(p.step == "install" for p in left if p) else doctor.INSTALL_STEPS


def _ring_on_questions(name: str, state: State | None = None) -> None:
    """From now on each question asked rings the user (harmonify.migration.attention) naming `name`: the project as
    typed until the migration exists, then the migration with its run's `state`."""
    count = itertools.count(1)
    terminal.asked = lambda: attention.attention(state, f"question:{next(count)}", "notify.question", name=name)


def _interrupted(signum: int, frame: object) -> None:
    for s in agent_loop.SIGNALS[1:]:  # SIGTERM, SIGHUP, SIGBREAK; once: a second signal can't cut the cleanup short
        if signal.getsignal(s) == _interrupted:
            signal.signal(s, agent_loop._ignore)
    raise KeyboardInterrupt


def _readable_here(path: Path) -> None:
    if e := config.unreadable(path):
        raise e


def _into(raw: str | None, migrations_dir: Path, new: bool = True, skip_existing: bool = False) -> Own | None:
    """--into's HarmonyOS project with its bundle name, refused when it can't be added to or (`new` False) the
    command starts no new migration."""
    if raw is None:
        return None
    if not new:
        raise config.ConfigError.keyed("migrate.into_new_only")
    path = Path(os.path.realpath(terminal.clean_path(raw)))
    there = next(p for p in (migrations_dir, *migrations_dir.parents) if p.exists())  # it may not be made yet
    # copying the project would copy the migration into itself
    if _under(host.canonical(there) / migrations_dir.relative_to(there), host.canonical(path)):
        key = "migrate.contains_migrations" + (".windows" if sys.platform == "win32" else "")
        raise config.ConfigError.keyed(key, folder=migrations_dir, path=path)
    return path, own_project.accept(path), skip_existing


def _start(arg: str, apk: str | None, cont: bool, ai: str | None = None, fixing: bool | str = False,
           into: str | None = None, skip_existing: bool = False) -> int:
    migrations_dir = Path(os.path.realpath(config.migrations_dir()))
    scaffold.sweep(migrations_dir)  # a killed setup's or unpack's leftover, before any free-space check
    toolchain.sweep()  # and a killed download's or tool unpack's
    build.sweep()  # and a killed Android build's settings and logins files
    path = Path(arg)
    if cont or fixing:
        _into(into, migrations_dir, False)
    # macOS: a migration's bare name first: from a folder macOS keeps harmonify out of, a name still continues it
    if sys.platform == "darwin" and not ("/" not in arg and not arg.startswith("~") and index.find(arg)):
        _readable_here(path)
    if not os.path.exists(path):
        _into(into, migrations_dir, False)
        return _by_name(arg, apk, ai, fixing)
    if path.is_dir():
        try:
            m, record = layout.open(path)  # a migration folder, or its harmonify-data/work
        except config.ConfigError as e:
            if e.key != "layout.not_migration":  # an old layout, a newer harmonify
                raise
        else:
            _named_only(apk)
            _into(into, migrations_dir, False)
            return _continue(index.find(str(m.folder))[0], fixing, ai)
        if fixing:  # a project folder: there is nothing to fix yet
            raise config.ConfigError.keyed("migrate.fix_on_project")
        return _new(path, apk, migrations_dir, cont, ai, _into(into, migrations_dir, skip_existing=skip_existing))
    if path.suffix.lower() == ".apk":
        raise config.ConfigError.keyed("migrate.apk_alone", path=path)
    if path.suffix.lower() == ".ipa":
        raise config.ConfigError.keyed("migrate.ipa_alone", path=path)
    if fixing and path.suffix.lower() == ".zip":
        raise config.ConfigError.keyed("migrate.fix_on_project")
    if path.suffix.lower() == ".zip" and path.is_file():  # a regular file: a FIFO would hang the read
        return _zip(path, apk, migrations_dir, cont, ai, _into(into, migrations_dir, skip_existing=skip_existing))
    _into(into, migrations_dir, False)
    return _by_name(arg, apk, ai, fixing)  # any other path is no project: refused naming what was given


def _named_only(apk: str | None) -> None:
    """A migration given by name or folder continues with its own original app: no other APK."""
    if apk:
        raise config.ConfigError.keyed("migrate.apk_on_name")


def _named_matches(arg: str) -> list[Entry]:
    """Match the full name in any state, or prefer unfinished migrations for a short name."""
    found = index.find(arg)
    if found and not any(e.name.casefold() == arg.casefold() or str(e.folder) == arg for e in found):  # the app part
        return [e for e in found if not index.finished(index.view(e))] or found[:1]
    return found


def _by_name(arg: str, apk: str | None, ai: str | None = None, fixing: bool | str = False) -> int:
    found = _named_matches(arg)
    if not found:
        if ("/" in arg or os.sep in arg or arg.startswith("~")) and not os.path.lexists(arg):  # a mistyped path
            raise config.ConfigError.keyed("migrate.no_path", path=arg)
        if not (names := [e.name for e in index.entries()]):
            raise config.ConfigError.keyed("migrate.unknown_none", name=arg)
        raise config.ConfigError.keyed("migrate.unknown", arg=arg, names=", ".join(names))
    _named_only(apk)
    if len(found) == 1:
        return _continue(found[0], fixing, ai)
    names = [e.name for e in found]
    options = [_safe(str(e.folder) if names.count(e.name) > 1 else e.name) for e in found]
    return _continue(found[_menu(t("status.pick"), options, 0)], fixing, ai)


def _continue(entry: Entry, fixing: bool | str = False, ai: str | None = None, project: Path | None = None,
              apk: Apk | None = None) -> int:
    """`project`, `apk`: the project folder as it was given and its --apk, when the migration was named by its
    project (`_continued`): the start records a moved project and saves the APK, as any continue does."""
    v = index.view(entry)
    if rules.blocked(v):  # before "done": a finished one under a refused name gets no install command that refuses
        blocks.say(migrations.hint(v) or "", err=True)
        return 1
    m = Migration(entry.folder)
    if fixing in (False, CHAT) and fix.interactive(m):  # interactive work that was left open goes on, with no question
        fixing = INTERACTIVE
    elif fixing == CHAT:  # one way in: a finished migration's list, where one key works on everything still
        fixing = INTERACTIVE if v.state == "done" else True  # open; one not finished is asked about, a fix on goes on
    if v.state == "done" and not fixing:
        name = migrations.continue_command(entry.folder).removeprefix("harmonify migrate ")
        data = features.load(entry.folder / layout.DATA)
        fixable = fix.anything(data)
        # without a feature list there is nothing to work through: only the line that says how to install it
        choice = _work_question(m, fixable) if data["rows"] else False
        if not choice:
            blocks.say(t("migrate.done_build_failed", name=name, project=finish.project_dir(m))
                       if v.detail == "final-build-failed" else t("migrate.done_fix" if fixable else "migrate.done",
                                                                  name=name))
            clear_offer.ask(m)  # a question the end screen's timeout left
            return 1
        fixing = choice
    if fixing and (refused := fix.refused(m, fixing == INTERACTIVE)) is not None:
        raise refused
    # a last run that didn't end done, no-progress or final-build-failed: asked, unless a fix is already on (the
    # interactive mode works on a finished migration only)
    if fixing and v.state != "done" and fix.active(m) is None:
        fixing = _fix_now(entry.name)
    if migrations.watch_tv_or_car(m, entry):
        raise _unsupported(entry.name)
    view = None
    if fixing == INTERACTIVE:
        # the list first, from the migration's files alone: no phone and nothing changed until the customer asks for
        # work, and no AI but the re-sort of old blocked reasons when its company was agreed to already, so each card
        # fits what the row needs. Work left open by a stop goes straight on
        # under the mask of every secret known without the signing files: what is typed there is checked against it
        record = layout.open(m.folder)[1]
        if record["format"] < layout.CHAT_FORMAT:  # type: ignore[operator]
            # what is typed on the list an older harmonify can't read (a step it doesn't know): it must refuse the
            # migration instead (layout.newer), so the record says this version's before anything is typed
            with agent_loop.migration_lock(m):
                record = layout.open(m.folder)[1] | {"format": layout.CHAT_FORMAT,
                                                     "harmonify": agent_loop._version()}
                layout.write_record(m, record)
        try:
            stored = secrets.get_accounts(str(record.get("id", "")))
        except secret_store.SecretStoreError:
            stored = []
        _resort_before_list(m, record, ai, stored)
        with masking.activate(build_mask(m, record, None, stored)):
            view = issues_screen.browse(m, entry.app or entry.name, resumed=fix.active(m) is not None)
        if view is None:
            blocks.say(t("issues.nothing_changed"))
            return 0
        if view.auto and not issues.jobs(view.load()[1]):  # asked for before any step: no sitting to finish first
            return _continue(index.find(str(entry.folder))[0], True, ai, project, apk)
        blocks.say(t("issues.starting"))
    _set_up_for(source_platform.recorded(m) or "android", entry.folder, m=m)
    # --ai: this run and every one after it on another AI than the migration's
    switch = _switch_to(entry.folder, ai)
    if not _consented_to(entry.folder, switch, bool(fixing)):
        return 1
    if view is None:
        blocks.say(t("rules.continuing", name=entry.name))
    code = _run(*_opened(entry, rules.current(switch or _ai_of(entry.folder)), project, apk, fixing=fixing,
                         switch=switch, given=view.accounts if view is not None and view.accounts else None), view=view)
    # the sitting finished in order: now everything still open, unless its own steps closed it all
    if view is not None and view.auto and code == 0 and fix.anything(features.load(m.data)):
        return _continue(index.find(str(entry.folder))[0], True, ai)
    return code


def _work_question(m: Migration, fixable: bool, ended: bool = False) -> str | bool:
    """A finished migration's question: work on what is left interactively (INTERACTIVE), automatically (True: the
    automatic fix, offered while it has something to work on), or leave it (False: also with no answer in time).
    `ended`: asked under the end screen of the run that just finished it."""
    n = issues.open_features(features.load(m.data))
    if (ended and not n) or not terminal.is_interactive():
        return False
    if not ended:
        blocks.say(t("migrate.finished_open_one" if n == 1 else "migrate.finished_open", n=n) if n else
                   t("migrate.finished_none"))
    choices: list[tuple[str | bool, str, str]] = [
        (INTERACTIVE, t("migrate.work.interactive"), t("migrate.work.interactive.about"))]
    if fixable:
        choices.append((True, t("migrate.work.auto"), t("migrate.work.auto.about")))
    choices.append((False, t("migrate.work.not_now" if ended else "migrate.work.leave"), ""))
    title = t("migrate.work.ask_end_one" if n == 1 else "migrate.work.ask_end", n=n) if ended else \
        t("migrate.work.ask_open" if n else "migrate.work.ask_none")
    # nothing starts by itself: with no answer in time it is left as it is, and the countdown says so
    i = terminal.menu(title, [text for _, text, _ in choices], default=len(choices) - 1, esc_cancels=False,
                      timeout=config.question_timeout(), about=[about for _, _, about in choices], spread=True,
                      done=t("migrate.work.done"))
    return choices[i if i is not None else -1][0]


def _fix_now(name: str) -> bool:
    """`harmonify chat` on a migration that hasn't finished: continue it (the default) or fix its open features now."""
    i = terminal.menu(t("fix.unfinished", name=_safe(name)), [t("fix.unfinished.continue"), t("fix.unfinished.fix")],
                      default=0, esc_cancels=False, timeout=config.question_timeout(), note=t("fix.unfinished.note"),
                      done=t("fix.unfinished.done"), answers=[t("fix.unfinished.continued"), t("fix.unfinished.fix")])
    return i == 1


def _unsupported(name: str) -> config.ConfigError:
    """A watch, TV, car or Mac app's migration (an older harmonify offered them) never continues."""
    return config.ConfigError.keyed("migrate.unsupported_unfinished", name=name, remove=migrations.remove_command(name))


def _consented(b: ai_backend.Backend) -> bool:
    """The consent for the provider of the migration's AI, asked until it is given for today's text; on the
    first run with the acknowledgement too, on one screen. Given before: its ✓ line. A "no" says so; nothing has been
    made or deleted yet."""
    provider = b.consent_id
    if consent.given(provider, "consent"):
        terminal.answered(t("consent.done", provider=b.provider), t("consent.done.given"))
    elif not (consent.ask_merged(provider) if consent.merged_needed(provider) else consent.ask(provider, "consent")):
        blocks.say(t("consent.declined", provider=b.provider, command=_safe(_ran)))
        return False
    _fast_line(b)
    return True


def _fast_on(b: ai_backend.Backend) -> bool:
    from harmonify.ai import codex

    return b.name == "gpt" and config.get("gpt_fast")[0] == "on" and codex.fast_supported()


def _fast_line(b: ai_backend.Backend) -> None:
    """GPT's ✓ line for Codex's fast tier while the run uses it (gpt_fast on, and this Codex lists it); none when
    off. Turned off just now because this Codex doesn't list it (codex.fast_probe): a line saying so instead."""
    from harmonify.ai import codex

    was_on = config.get("gpt_fast")[0] == "on"
    if _fast_on(b):
        terminal.answered(t("start.done.fast"), t("start.done.fast_on"))
    elif was_on and codex.fast_turned_off():
        blocks.say(t("start.fast.turned_off"))


def _ask_fast(b: ai_backend.Backend) -> None:
    """A new GPT migration's question about Codex's fast tier, while gpt_fast is off, this Codex lists it and the
    customer hasn't said "don't ask again" (kept until gpt_fast is turned on): turn it on, not this time (also no
    answer), or don't ask again."""
    from harmonify.ai import codex

    if b.name != "gpt" or config.get("gpt_fast")[0] == "on" or config.fast_declined() or not codex.fast_supported():
        return
    answers = [t("start.fast.on"), t("start.fast.not_now"), t("start.fast.never")]
    said = [t("start.done.fast_on"), t("start.done.fast_off"), t("start.done.fast_never")]  # its ✓ line's words
    i = terminal.menu(t("start.fast.ask"), answers, default=1, esc_cancels=False, timeout=config.question_timeout(),
                      note=t("start.fast.note"), done=t("start.done.fast"), answers=said, unanswered=1)
    if i == 0:
        config.set_value("gpt_fast", "on")
        config.decline_fast(False)
    elif i == 2:
        config.decline_fast()


def _consented_to(folder: Path, switch: str | None = None, fixing: bool = False) -> bool:
    """_consented for an existing migration: its own AI, or the one --ai switches it to. A switch of a migration whose
    service settings files the AI may read asks that question again, for the new company: only a yes switches;
    a no gives the command that does the same work on its own AI (`fixing`: `harmonify chat`)."""
    record = ai_backend.record(m := Migration(folder))
    b = _own_ai(m, _switched(record, switch))
    if not _consented(b):
        return False
    answers = record.get("answers")
    if switch is None or not (isinstance(answers, dict) and answers.get("service_configs") == "allowed"):
        return True
    source = m.work / "source"
    found = withhold.scan(source, allow_service=False).service if source.is_dir() else ()
    if not found or start_questions.ask_service(found, b.provider, switching=True) == "allowed":
        return True
    blocks.say(t("migrate.service_not_switched", name=_safe(m.name), provider=b.provider,
                 command=_chat_command(m) if fixing else migrations.continue_command(folder)))
    return False


def _chat_command(m: Migration) -> str:
    return "harmonify chat " + migrations.continue_command(m.folder).removeprefix("harmonify migrate ")


def _switch_to(folder: Path, ai: str | None) -> str | None:
    """--ai's AI when it isn't the migration's own and an AI runs next: never for a finish with only its install
    or last step left, where none does (no consent asked, nothing switched)."""
    if not ai or ai == _ai_of(folder):
        return None
    left = finish.pending(Migration(folder))
    return ai if left is None or left.step == "check" else None


def _switched(record: dict[str, object], ai: str | None) -> dict[str, object]:
    """`record` as a run on AI `ai` sees it: its run's AI, login, model, effort and custom service today's
    settings for `ai`. Unchanged when `ai` is None."""
    if ai is None:
        return record
    run = record.get("run") if isinstance(record.get("run"), dict) else {}
    now = rules.current(ai)
    return record | {"run": {k: v for k, v in run.items() if k not in rules.KEPT}  # type: ignore[union-attr]
                     | {k: now[k] for k in (*rules.KEPT, "login") if k in now}}


def _own_ai(m: Migration, record: dict[str, object]) -> ai_backend.Backend:
    """A migration's backend. On the customer's own AI service, that service (the one it started with, its model put
    right after "model not found" as the run will keep it) is the custom service for every check, consent and
    question of this command, whatever the settings say now."""
    b = ai_backend.of(record)
    if b.name == "custom":
        from harmonify.ai import custom

        b = ai_backend.of({"run": rules.kept_ai(m, record["run"])[0]})  # type: ignore[arg-type]
        custom.pin(b.service)  # type: ignore[attr-defined]
    return b


def _acknowledged(b: ai_backend.Backend) -> None:
    """Right after the danger question: the acknowledgement for the migration's AI, asked until it is given for today's
    text and live login kind, which it names. A "no" stops before anything is made, like the danger question's."""
    if not consent.ask(b.consent_id, "ack"):
        raise config.ConfigError.keyed("consent.declined", provider=b.provider, command=_safe(_ran))


def _opened(entry: Entry, settings: dict[str, object], project: Path | None = None, apk: Apk | None = None,
            fixing: bool | str = False, switch: str | None = None, given: list[Account] | None = None) -> Start:
    """A migration to continue, after doctor and the signing load. Its run first (under the run lock) records a moved
    project folder, saves an --apk where the original app never installed, and reconciles the run settings, printing
    what each did. `fixing`: a fix not on yet asks first for what only the user can give, then starts under the run
    lock (harmonify.migration.fix). `switch`: the AI --ai runs it on from now on, recorded under the run lock before
    anything runs, the code check left by a finish included. `fixing` INTERACTIVE: the fix is the interactive
    mode's, which asks nothing here (`given`: the test accounts, the one the customer gave on its card first)."""
    m, record = layout.open(entry.folder)
    record = _switched(record, switch)
    interactive_ = fixing == INTERACTIVE or fix.interactive(m)
    if (left := finish.pending(m)) is not None and left.step == "check":  # the code check: the AI's own start checks
        b = _own_ai(m, record)
        _checks(b.name, m.folder.parent, None, m)
        key_ok = _danger(b, record.get("key_ok"))
        _acknowledged(b)

        def keep_ok() -> list[str]:  # the switch and the danger question's yes, recorded as a continue's _prepare does
            lines = _written(m, lambda: rules.reconcile_ai(m, layout.open(m.folder)[1], rules.current(switch))) \
                if switch else []
            if key_ok:
                _written(m, lambda: layout.write_record(m, layout.open(m.folder)[1] | {"key_ok": key_ok}))
            return lines

        return m, record, signing.Ready(None, None, None), keep_ok if key_ok or switch else None, \
            start_questions.finish_accounts(m), False, None, left
    if left is not None:  # finished without a round: nothing about the AI or Android
        sign = _signing(record.get("run"), record, ai_backend.of(record).provider) if left.step == "install" else signing.Ready(None, None, None)
        # its install's step builds again: on today's tools, said as a continue says it
        tools = (lambda: _written(m, lambda: rules.reconcile_tools(m, layout.open(m.folder)[1], settings))) \
            if left.step == "install" else None
        return m, record, sign, tools, start_questions.finish_accounts(m), False, None, left
    b = _own_ai(m, record)
    # a fix: a finished migration's original app, deleted at done, is built again from the project (or the run says
    # it compares with the source code only)
    fixing = bool(fixing) and fix.active(m) is None
    original = _original_back(m) if fixing else ""
    # the migration's own AI: it keeps the one it started with
    # a licence or a download refused: asked again by the checks; accepted, the build is reopened. An Intel-only
    # program: tried again once Rosetta is installed (the same build would only fail again). A Java harmonify couldn't
    # get: tried again (that Java installed since, or a newer plugin in the project). An Xcode too old for the AI's
    # fix: tried again once updated. A refused login is _repositories_again's
    again = (why := build.fallback_why(record)) in build.REOPEN and why != "access" and (why != "intel_macos" or host.rosetta()) \
        and (why != "xcode_old" or (x := xcode.installed()) is None or x.major >= xcode.BOX_MAJOR)
    # an --apk given now is the original app: nothing is built, so nothing is asked for it
    builds = apk is None and m.original.is_dir() and (build.pending(m, record) or again or original == "copied")
    # a "no" keeps the source-only ending, or after a stop inside a reopened build records it again
    ios = record.get("source_platform") == "ios"  # Xcode checked, nothing of Android's (its build is Xcode's)
    gradle = m.original if builds and not ios else None
    refused = _checks(b.name, m.folder.parent, "ios" if ios else phones.android_kind(record), m,
                      _build_parts(gradle, record), gradle,
                      majors=build.recorded_majors(record), keep=build.carried(record) is not None)
    if record.get("source_apk") is not True:  # an app given once the original ran is ignored (_prepare)
        _bundletool(apk)
    sign = _signing(record.get("run"), record, ai_backend.of(record).provider)
    key_ok = _danger(b, record.get("key_ok"))  # with the signing load
    _acknowledged(b)
    # a Java the checks just installed included; the migration's own AI's settings
    settings = settings | rules.current(switch or _ai_of(m.folder))
    # the start questions: skipped while a finish is pending, where start_questions.finish_accounts reads the accounts
    answers: dict[str, object]
    if given is not None:  # given on the interactive mode's card just now: kept in the store there
        answers, accounts = start_questions.account_answers("given", given), given
    elif interactive_:  # asked on its screen, on the issue that needs one: the store's, read quietly
        answers = {}
        try:
            accounts = secrets.get_accounts(str(record.get("id", "")))
        except secret_store.SecretStoreError:
            accounts = []
    else:
        answers, accounts = start_questions.ask_continue(m, record, b.provider)
    setup = False
    if fixing:  # before the questions, and before the interactive mode's first step (sorted already: nothing)
        _resort(m, b, rules.kept_ai(m, record["run"])[0], accounts, sign.signer)
    if fixing and not interactive_:
        accounts, setup = _fix_asks(m, b.provider, answers, accounts, sign.signer)
        if not fix.anything(features.load(m.data), bool(accounts), setup):  # the answers opened nothing
            if finished := index.finished(index.view(entry)):  # it keeps no account just given, as at its end,
                at_done(m, record)
            # nor the copies _original_back made, which the next fix makes again. original/ is moved where
            # fix.restore_original clears a stopped try's first: a fix takes any original/ as whole
            if finished and original == "copied":
                with contextlib.suppress(OSError):  # one that can't be moved stays whole, for the next fix
                    files.remove_tree(m.data, fix.COPY)
                    m.original.chmod(m.original.stat().st_mode | stat.S_IWUSR)  # read-only can't change parent (macOS)
                    files.replace(m.original, m.data / fix.COPY)
                    for copy in (fix.COPY, "git"):
                        files.remove_tree(m.data, copy)
            raise config.ConfigError.keyed("migrate.fix_nothing", name=m.name)
    # a login given after an `access` fallback, or the licence and downloads accepted again; never with an --apk
    reopen = (apk is None and not ios and _repositories_again(m, record, answers)) or (again and builds and not refused)
    step3 = reopen or (builds and (build.pending(m, record) or original == "copied") and refused != DECLINED
                       and not _licence_ends(refused, record))

    def prepare() -> list[str]:
        if fixing and original:  # the original app's build runs again, or source-only without a project
            rec = layout.open(m.folder)[1]
            ab = {"outcome": "", "reopen": True} if original == "copied" else \
                {"outcome": "source-only", "why": fix.NO_PROJECT if original == "gone" else fix.CHANGED,
                 "text": str(rec.get("project") or "")}
            _written(m, lambda: layout.write_record(m, rec | {"android_build": ab}))
        lines = _written(m, lambda: _prepare(m, settings, project, apk, answers, refused, key_ok, reopen=reopen,
                                             switched=switch is not None))
        if fixing or fix.active(m) is not None:  # a stop inside a fix's start: it finishes now
            try:
                n = _written(m, lambda: fix.start(m, bool(accounts), interactive_, setup))
            except finish.FinishError as e:
                raise config.ConfigError.keyed(e.key, name=m.name, path=e.path, why=e.why) from None
            if fixing and not interactive_:
                lines.append(t("fix.started_one") if n == 1 else t("fix.started", n=n))
        if original in ("gone", "changed"):
            lines.append(t("fix.no_project" if original == "gone" else "fix.project_changed", name=m.name))
        return lines

    return m, record, sign, prepare, accounts, apk is not None and record.get("source_apk") is not True, step3, None


def _resort(m: Migration, b: ai_backend.Backend, run: dict[str, object], accounts: list[Account],
            signer: signing.Signer | None) -> None:
    """A fix's start, the automatic one or the interactive mode (before its list when the AI's company was agreed to,
    else once it is): the account rows written before kinds get today's category first, in one short session
    of the AI, model and effort this run uses (`b`, `run`: a --ai switch's), under the run lock, its log and
    the run's mask. A failed one changes nothing: those rows are asked about as before."""
    from harmonify.migration import resort
    from harmonify.migration.inventory import Inventory
    from harmonify.system.processes import Run

    if not (rows := resort.unsorted(features.load(m.data))):
        return
    model, effort = ai_backend.DEFAULTS.get(b.name, ("", ""))
    with terminal.working(t("fix.resorting_one") if len(rows) == 1 else t("fix.resorting", n=len(rows)), clock=True), \
            agent_loop.migration_lock(m), migration_log.opened(m), \
            masking.activate(build_mask(m, layout.open(m.folder)[1], signer, accounts)):
        units = Run(m.work)
        units.open()
        try:
            inventory = Inventory(m, units, b.name, str(run.get("model") or model), str(run.get("effort") or effort))
            inventory.backend = b  # a custom service's as this run pinned it, not the record's
            ran = resort.run(m, inventory)
        finally:
            units.close()
        if ran:  # the rows' new words and the session's tokens, in the report even when no run follows (fix_nothing)
            agent_loop._write_report(m)


def _resort_before_list(m: Migration, record: dict[str, object], ai: str | None, accounts: list[Account]) -> None:
    """The interactive mode's re-sort before its list, on the migration's own AI, only when nothing would be
    asked first: no --ai switch to another AI (its consent and service files question come after the list), the AI's
    company agreed to and no billing question due for a key login. Anything those checks can't settle (a login that
    can't be read, a broken setting) is "not now": the list opens, and the sort runs once consent is asked, before the
    first step. Nothing to sort: no check at all, so the list opens from the migration's files alone."""
    from harmonify.migration import resort

    if not resort.unsorted(features.load(m.data)):
        return
    try:
        if _switch_to(m.folder, ai) is not None:
            return
        b = _own_ai(m, record)
        if not consent.given(b.consent_id) or _danger_due(b, record.get("key_ok")):
            return
    except config.ConfigError:
        return
    _resort(m, b, rules.kept_ai(m, record["run"])[0], accounts, None)  # type: ignore[arg-type]


def _fix_asks(m: Migration, provider: str, answers: dict[str, object], accounts: list[Account],
              signer: signing.Signer | None) -> tuple[list[Account], bool]:
    """The automatic fix's first step: the rows only the user can unblock. Those behind an account get the test
    account question when the run has none (unless the continue just asked it); those waiting for AppGallery Connect
    are checked again on a yes (no answer: left as they are); those only a release build can check are named.
    Returns the run's accounts and that yes."""
    data = features.load(m.data)
    if rows := fix.account_rows(data):
        blocks.say(t("fix.account_rows", names=_row_names(m, rows)))
        if not accounts and "test_account" not in answers:
            state, accounts = start_questions.ask_account(provider)
            answers |= start_questions.account_answers(state, accounts)
            if accounts:
                start_questions.put(str(layout.open(m.folder)[1].get("id", "")), accounts)
    setup = False
    if rows := fix.setup_rows(data):  # every name a yes reopens, under the mask: they are the AI's words
        with masking.activate(build_mask(m, layout.open(m.folder)[1], signer, accounts)) as mask:
            # masked whole before the name is cut out: a secret can hold the ": " it ends at
            zh = translation.shown(m)
            names = {n.casefold(): zh(n) for n in (features.blocked_name(mask.text(r["reason"])) or "******" for r in rows)}
            setup = bool(terminal.confirm(t("fix.setup_ask", names=", ".join(map(_safe, names.values()))), default=False,
                                          details=t("fix.setup_why"), esc_cancels=False,
                                          timeout=config.question_timeout()))
    if rows := fix.release_rows(data):
        blocks.say(t("fix.release_rows", names=_row_names(m, rows)))
    return accounts, setup


def _waiting_names(m: Migration) -> str:
    """What the blocked features wait for in AppGallery Connect, in the AI's words: the first five names."""
    zh = translation.shown(m)
    names = [_safe(zh(name)) for name, *_ in needs_you.waiting(m).get("agc", [])]
    return ", ".join(names[:5]) + (t("fix.more", n=len(names) - 5) if len(names) > 5 else "")


def _original_back(m: Migration) -> str:
    """A fix's original app again: "copied" (the project, or its zip unpacked again, copied back to original/ for
    its build; a fix stopped after its copy finds it there), "gone" (the project is no longer there) or "changed"
    (it isn't the project the migration started from): the run then compares with the source code only. "" when
    nothing is needed. A copy that fails stops before anything else changed."""
    if not fix.needs_original(m):
        return ""
    if m.original.is_dir():  # a fix stopped after its copy: read-only, as a stop right after the move may not be
        scaffold.read_only(m.original)
        return "copied"
    with contextlib.suppress(OSError):  # a stopped try's copy, before its space is counted (restore_original retries)
        files.remove_tree(m.data, fix.COPY)
    project = Path(str(layout.open(m.folder)[1].get("project") or ""))
    zipped = project.suffix.lower() == ".zip" and project.is_file()
    if not (zipped or project.is_dir()):
        return "gone"
    need = scaffold._tree(project)[0] if not zipped else 0  # _unpack checks a zip's size itself
    if need > shutil.disk_usage(m.data).free - scaffold.SPARE:
        raise scaffold.copy_space(m, need)
    blocks.say(t("migrate.copying"))
    try:
        if not zipped:
            return "copied" if fix.restore_original(m, project) else "changed"
        if os.path.lexists(m.data / fix.UNZIP):
            files.remove_tree(m.data, fix.UNZIP)
        _unpack(project, m.data / fix.UNZIP, m.data)
        root = _zip_root(m.data / fix.UNZIP, layout.open(m.folder)[1])
        return "copied" if root is not None and fix.restore_original(m, root, move=True) else "changed"
    except BaseException as e:
        with contextlib.suppress(OSError):  # the half copy: a full disk keeps nothing of it
            if os.path.lexists(m.data / fix.COPY):
                files.remove_tree(m.data, fix.COPY)
        if not isinstance(e, Exception) or isinstance(e, config.ConfigError):
            raise
        if scaffold._no_space(e):
            raise scaffold.copy_space(m, need) from None
        if isinstance(e, OSError):
            raise config.unwritable(m.data, e) from None
        raise
    finally:
        with contextlib.suppress(OSError):
            if os.path.lexists(m.data / fix.UNZIP):
                files.remove_tree(m.data, fix.UNZIP)


def _zip_root(unpacked: Path, record: dict[str, object]) -> Path | None:
    """The project in a zip unpacked again, found as _zip found it at the start; None when the migration's kind of app
    isn't there, or isn't there once (the zip changed since)."""
    base = _zip_base(unpacked)
    kind = "ios" if record.get("source_platform") == "ios" else "android"
    try:
        found = source_platform.found(base, upward=False).get(kind)
    except config.ConfigError:  # several projects now
        return None
    return None if found is None else _zip_app(kind, found, base)[0]


def _zip_base(dest: Path) -> Path:
    """Where a zip unpacked at `dest` is looked in for apps: a zip holding only one folder (GitHub's do) from that
    folder, so android/ and ios/ inside it are the both case; find_root gives an Android project the same root either
    way."""
    tops = [d for d in dest.iterdir() if not d.name.startswith(".") and d.name != "__MACOSX"]
    return tops[0] if len(tops) == 1 and tops[0].is_dir() else dest  # unpacked: no links (_unpack)


def _zip_app(kind: str, found: Path, base: Path) -> tuple[Path, Path | None]:
    """A zip's project folder and Xcode file: an iOS app's project is the folder it was looked in (`found` is its
    Xcode file), an Android app's the Gradle root found."""
    return (base, found) if kind == "ios" else (found, None)


def _row_names(m: Migration, rows: list[dict]) -> str:
    zh = translation.shown(m)
    names = ", ".join(_safe(zh(r["name"])) for r in rows[:5])
    return names + (t("fix.more", n=len(rows) - 5) if len(rows) > 5 else "")


def _written[T](m: Migration, prepare: Callable[[], T]) -> T:
    """A continue's record changes under the run lock; a full or read-only disk under a record or index write is
    said, never a traceback."""
    try:
        return prepare()
    except OSError as e:
        where = Path(e.filename).parent if isinstance(e.filename, str) and e.filename else m.records
        raise config.unwritable(where, e) from None


def _repositories_again(m: Migration, record: dict[str, object], answers: dict[str, str]) -> bool:
    """A continue's private-repository question: for a build still to run, the logins harmonify lacks;
    after an `access` fallback, the refused host's logins again. True when a login was given for that fallback: the
    build is reopened."""
    why = build.fallback_why(record)
    if not m.original.is_dir() or (m.records / build.ORIGINAL_APK).is_file() \
            or (m.records / build.ORIGINAL_APP).is_dir():  # an app saved: no build
        return False
    if not (build.pending(m, record) or why == "access"):
        return False
    mid = str(record.get("id") or "")
    have: dict[str, str] = {}
    with contextlib.suppress(secret_store.SecretStoreError):
        have = secrets.get_repositories(mid)
    refused: frozenset[str] = frozenset()
    if why == "access":  # the refused host's names are asked again, whatever was stored or the user's file holds
        host = str((record.get("android_build") or {}).get("host") or "")  # type: ignore[union-attr]
        refused = frozenset(n for r in repos.private(m.original) if r.host == host for _, n in r.names)
    state, given = start_questions.ask_repositories(m.original, str(record.get("app") or m.name), have, again=refused)
    if state:
        answers["repositories"] = state
    start_questions.put_repositories(mid, have, given)
    return why == "access" and bool(given)


def _prepare(m: Migration, settings: dict[str, object], project: Path | None, apk: Apk | None,
             answers: dict[str, str] | None = None, refused: str | None = None, key_ok: str | None = None,
             reopen: bool = False, switched: bool = False) -> list[str]:
    """Its lines are the live screen's notices: it runs under the screen. `answers`: the start questions' new
    answers, written here under the run lock. The run settings are reconciled; the signing choice is recorded right
    after (phones.Phones.signing_ready: choose alone owns the pair and the bundle name). `refused`: a licence only the
    Android build needs, refused by the checks: the build's fallback is recorded unless one is already. `key_ok`: the
    danger question's yes for a key login. `reopen`: a source-only build whose missing piece was given at this start
    (a licence accepted, a login given): the original app's build runs again from a fresh copy."""
    lines = []
    rec = layout.open(m.folder)[1]
    if key_ok:
        layout.write_record(m, rec := rec | {"key_ok": key_ok})
    if _licence_ends(refused, rec):
        layout.write_record(m, rec := rec | {"android_build": _licence_fallback(str(refused))})
    carried = {"parts": list(build.recorded_parts(rec)), "majors": list(build.recorded_majors(rec))}
    if refused == DECLINED and not build.fallback_why(rec):  # a "no" after a stop inside a reopened build: its
        # downloads refused again, the source-only ending it reopened comes back
        layout.write_record(m, rec := rec | {"android_build": {"outcome": "source-only", "why": "parts",
                                                               **{k: v for k, v in carried.items() if v}}})
    if reopen and build.fallback_why(rec):  # the parts asked for again go with it: the build installs them first
        layout.write_record(m, rec := rec | {"android_build": {"outcome": "", "reopen": True,
                                                               **{k: v for k, v in carried.items() if v}}})
    if answers:
        old = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        layout.write_record(m, rec := rec | {"answers": {**old, **answers}})  # type: ignore[dict-item]
    if project is not None and rec.get("project") != str(project):  # moved or re-cloned: "this project" now
        layout.write_record(m, rec := rec | {"project": str(project)})
        index.add(m, rec)
    if apk is not None and apk.kind == "ios":  # its Simulator is new each run: the original ran once, it stays
        ios_given.fits(apk.platform, ios_build.ios_kind(rec))
        if any(r.get("type") == "original-app" and r.get("installed") is True for r in records.read(m)):
            lines.append(t("rules.app_ignored", name=m.name))
        else:
            had = (m.records / build.ORIGINAL_APP).is_dir()
            agent_loop.save_app(m, apk.path)
            lines.append(t("rules.app_replaced" if had else "rules.app_reopen", name=m.name))
            rec = layout.open(m.folder)[1]
    elif apk is not None:
        if rec.get("source_apk") is True:
            lines.append(t("rules.apk_ignored", name=m.name))
        else:
            had = (m.records / agent_loop.ORIGINAL_APK).is_file()
            agent_loop.save_apk(m, apk.path)
            lines.append(t("rules.apk_replaced" if had else "rules.apk_reopen", name=m.name))
            rec = layout.open(m.folder)[1]
    lines += rules.reconcile(m, rec, settings, switched)
    index.add(m, layout.open(m.folder)[1])  # the index's copy of the tools it uses, refreshed with its record
    return lines


def _apk(raw: str | None) -> Apk | None:
    if raw is None:
        return None
    path = Path(terminal.clean_path(raw))
    _readable_here(path)  # here, where the path is made: --apk=~/... reaches harmonify unexpanded
    if not (path.is_file() or path.is_dir()):  # a regular file or a .app: a FIFO would hang the read
        raise config.ConfigError.keyed("migrate.apk_missing", path=path)
    path = ios_given.archived(path)
    kind = ios_given.kind(path)
    if kind == "ios":
        try:
            app = ios_given.read(path)
        except ValueError:
            raise config.ConfigError.keyed("migrate.ios_app_bad", path=path) from None
        ios_given.check(app)
        return Apk(path.resolve(), app.bundle, kind, app.platform)
    if kind == "android":
        try:
            return Apk(path.resolve(), apk_file.package(path))
        except ValueError:
            raise config.ConfigError.keyed("migrate.apk_bad", path=path) from None
    with contextlib.suppress(ValueError):  # a split APK set or an App Bundle
        return Apk(path.resolve(), android_given.app_id(path))
    return Apk(path.resolve(), "", "")  # neither: refused by the project's kind (_fits)


def _fits(apk: Apk | None, kind: str) -> None:
    """The app given is of the project's kind: an Android app for an Android project, an iOS app for an iOS one."""
    if apk is None or apk.kind == kind:
        return
    if kind == "ios":
        raise config.ConfigError.keyed("migrate.apk_android_on_ios" if apk.kind else "migrate.ios_app_bad",
                                       path=apk.path)
    raise config.ConfigError.keyed("migrate.ios_app_on_android" if apk.kind else "migrate.apk_bad", path=apk.path)


def _under(path: Path, top: Path) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(top), os.path.realpath(path)]) == os.path.realpath(top)
    except ValueError:  # another drive (Windows)
        return False


def _inside_migration(path: Path) -> Migration | None:
    real = Path(os.path.realpath(path))
    return next((Migration(d) for d in [real, *real.parents] if index._record(d) is not None), None)


def _ai_of(folder: Path) -> str:
    """The AI a migration records (claude when an old record names none)."""
    return ai_backend.of(index._record(folder) or {}).name


def _ios_root(path: Path, gradle: Path | None) -> Path:
    """Keep the Gradle ancestor an iOS app's Xcode build phase needs in its copy."""
    return gradle if gradle is not None and gradle in path.parents else path


def _new(given: Path, raw_apk: str | None, migrations_dir: Path, cont: bool, ai: str | None = None,
         into: Own | None = None) -> int:
    named, given = Path(os.path.abspath(given)), _app_folder(given)
    if (m := _inside_migration(given)) is not None:
        if layout.bad_name(m.folder):  # not "or continue it": that would refuse
            raise config.ConfigError.keyed("layout.bad_name", path=m.folder)
        raise config.ConfigError.keyed("migrate.inside_migration", path=given, name=m.name)
    apk = _apk(raw_apk)
    kind, root, project = _pick_source(given, given, apk=apk.kind if apk else "", cont=cont, named=named)
    marker = root if kind == "ios" else None
    if marker and _named_marker(marker, named):
        marker = named  # B.xcodeproj named beside A's, or beside a workspace that isn't its own
    if marker:  # an iOS app: the folder given is copied, Xcode's file in it read; one inside a Gradle root (Kmp/iosApp)
        gradle = source_platform.found(given).get("android")  # that root: its Xcode build phase runs ../gradlew
        root = _ios_root(given, gradle)
        if not (cont and _finish_left(kind, root)):  # an Android app's is checked in _make, after its variant
            _set_up_for(kind, marker)
    if not cont and _under(migrations_dir, root):  # a new one: copying it would copy the migration into itself
        key = "migrate.contains_migrations" + (".windows" if sys.platform == "win32" else "")  # no other folder there
        raise config.ConfigError.keyed(key, folder=migrations_dir, path=root)
    terminal.answered(t("start.done.project_ios" if marker else "start.done.project"),  # also when found above or inside `given`
                      _safe(terminal.short_path(marker or root)))
    made = _make(root, None, apk, None, cont, ai=ai, marker=marker, project=project, into=into)
    return made if isinstance(made, int) else _run(*made)


def _zip(path: Path, raw_apk: str | None, migrations_dir: Path, cont: bool, ai: str | None = None,
         into: Own | None = None) -> int:
    """Unpacked into the new migration's .setup folder, its project becoming work/source by a rename. A
    zip a migration came from is read without asking; a first-time zip asks, default No."""
    path = Path(os.path.realpath(path))
    apk = _apk(raw_apk)
    if any(e.project == str(path) for e in index.entries()):
        blocks.say(t("migrate.zip_reading", zip=path.name))
    elif not terminal.confirm(t("migrate.zip_ask", zip=path.name), default=False, details=t("migrate.zip_why"),
                              esc_cancels=False, timeout=config.question_timeout()):
        blocks.say(t("migrate.zip_no"))
        for v in index.views():  # a moved or downloaded-again zip: its app ID can't be read without unpacking
            if not index.finished(v) and not rules.blocked(v) and v.entry.project.lower().endswith(".zip") \
                    and Path(v.entry.project).name == path.name:
                blocks.say(t("migrate.zip_no_continue", name=v.entry.name))
        return 1
    else:
        blocks.say(t("migrate.unzipping", zip=path.name))
    config.private_dir(migrations_dir, own=not config.value("migrations_dir"))  # the default is harmonify's own
    setup = scaffold.new_setup(migrations_dir, path.stem)
    try:
        with scaffold.setup_lock(setup):  # held until the creation's rename: another settings folder's sweep leaves it
            dest = setup / layout.DATA / "zip"
            _unpack(path, dest, migrations_dir)
            try:
                base = _zip_base(dest)
                kind, root, project = _pick_source(base, path, upward=False, apk=apk.kind if apk else "", cont=cont)
            except config.ConfigError as e:
                if e.key == "migrate.several_projects":
                    raise config.ConfigError.keyed("migrate.zip_several", zip=path.name,
                                                   names=e.params["names"]) from None
                if e.key == "migrate.several_ios":  # "give one of them" can't be done inside a zip
                    raise config.ConfigError.keyed("migrate.zip_several_ios", zip=path.name,
                                                   names=e.params["names"]) from None
                if e.key == "migrate.ios_macos_only":
                    raise config.ConfigError.keyed(e.key, path=path) from None
                raise config.ConfigError.keyed("migrate.no_project", path=path) from None
            if kind == "ios" and not (cont and _finish_left(kind, path)):
                _set_up_for(kind, path)
            root, marker = _zip_app(kind, root, base)
            made = _make(root, path, apk, setup, cont, t("migrate.zip_done", zip=path.name), ai=ai, marker=marker,
                         project=project, into=into)
    finally:  # a refusal, a continue decision, any exception or a signal; after a creation it is gone already
        scaffold.remove(setup)
    return made if isinstance(made, int) else _run(*made)


def _pick_source(path: Path, shown: Path, *, upward: bool = True, apk: str = "",
                 cont: bool = False, named: Path | None = None) -> tuple[str, Path, Project | None]:
    """Which app at `path` to migrate: its kind, Gradle root or Xcode file, and its project when already read. An iOS
    app is refused off Apple silicon, or passed over when an Android app is beside it; a folder holding both on a Mac
    asks, the Android app first, unless it is inside the Android project (the iOS app then), the other app grey on a
    Mac set up for one kind. `shown`: the path the user gave (the zip). `apk`: the kind of app --apk gives ("" for
    none): the app of that kind beside the other is taken unasked, an Android app's for an app of neither kind. With `cont` (--continue), an unfinished migration of a phone
    app keeps its kind when this Mac is set up for it. `named`: the Xcode file the user gave (Repo/ZApp.xcodeproj):
    the iOS app judged, never another project beside it (AFramework.xcodeproj)."""
    apps = source_platform.found(path, upward=upward)
    if "ios" in apps and apk == "ios":
        apps.pop("android", None)
    if "android" in apps and (apk or android.refused(apps["android"]) is not None):  # Flutter, React Native: _make
        apps.pop("ios", None)  # refuses it
    if "ios" in apps and not source_platform.ios_host():
        if "android" not in apps:
            raise config.ConfigError.keyed("migrate.ios_macos_only", path=shown)
        del apps["ios"]
    if named is not None and "ios" in apps and _named_marker(apps["ios"], named):
        apps["ios"] = named
    if not apps:
        android.find_root(path, upward=upward)  # raises the Android refusal
    if len(apps) == 1:
        kind, root = next(iter(apps.items()))
        return kind, root, None
    shown_android = root = apps["android"]
    gradle = {p: Path(os.path.realpath(f)) for p, f in android.app_modules(root).items()}
    mine = set(gradle)  # the Android apps of the folder given: all of them, or those below it
    if root in Path(os.path.abspath(path)).parents:  # inside the Android project; folders compared as they resolve
        here, real = Path(os.path.realpath(path)), Path(os.path.realpath(root))  # (modules/../app, a link to app/)
        modules = [f for f in gradle.values() if f != real]
        if any(f == here or f in here.parents for f in modules):  # in an app module: app/ holding app/vendor/SDK...
            if here in Path(os.path.realpath(apps["ios"])).parents[:2] and here not in modules \
                    and not source_platform.builds_no_app(apps["ios"]):  # ...but app/ios or
                return "ios", apps["ios"], None  # app/ios/Weather holding the iOS app is the one the user named
            return "android", root, None
        if not (below := [f for f in modules if here in f.parents]) and any((here / s).is_file() for s in
                                                                             android.SCRIPTS):  # a library module:
            return "android", root, None  # shared/ holding shared/vendor/SDK.xcodeproj
        if not below:  # the iOS app the user pointed at: Kmp/iosApp,
            return "ios", apps["ios"], None  # or Kmp/ios holding Xcode's ios/Kmp/Kmp.xcodeproj
        mine = {p for p, f in gradle.items() if f in below}
        shown_android = Path(path) / os.path.relpath(below[0], here)  # Mono/apps/weather holding app/ and ios/: the
        # both case, its row the module, named from the folder as given
    if source_platform.builds_no_app(apps["ios"]):  # an SDK's Xcode project or a library package at the root
        return "android", root, None
    only = config.source_apps()  # a Mac set up for one kind: _set_up_for refuses the other
    if cont:
        try:  # a watch, TV or car app's migration never continues: it keeps no kind
            grey = {(v.module, v.name) for v in android.read(root).variants if v.offer in android.UNSUPPORTED}
        except config.ConfigError:
            grey = set()
        kinds = _unfinished_kinds(apps, mine, {os.path.realpath(root), os.path.realpath(shown)}, path, grey)
        if named is not None and named.suffix in (".xcodeproj", ".xcworkspace"):
            kinds.discard("android")
        if len(kinds) == 1:
            kind = kinds.pop()
            marker = apps["ios"] if kind == "ios" else None
            copy = _ios_root(path, root) if marker else root
            identity = Path(os.path.realpath(shown if path != shown else copy))
            if (only in ("both", kind) or _finish_left(kind, identity)):
                try:
                    project = _read_project(copy, identity, marker)
                except config.ConfigError:
                    pass  # its app or variants are unknown: ask which platform before its reader refuses it
                else:
                    best = index.unfinished_variant(identity, project.variants) or next(  # a phone app's: one
                        (v for v in project.variants if v.offer not in android.UNSUPPORTED), None)  # that continues
                    matches = index.unfinished_of(identity, best) if best is not None else []
                    if matches and not rules.blocked(matches[0]):
                        return kind, apps[kind], project

    def rel(p: Path) -> str:  # "." for the folder given; never "..": the Android root, or its module, is at or below
        return Path(os.path.relpath(p, path)).as_posix()

    off = {"android": [1], "ios": [0]}.get(only, [])
    i = _menu(t("migrate.which_app_ios", path=shown),
              [t("migrate.which_app_ios.android", folder=rel(shown_android) + "/"),
               t("migrate.which_app_ios.ios", project=rel(apps["ios"]))], int(only == "ios"),
              disabled=off, note=t(f"migrate.which_app_ios.only_{only}") if off else "")
    kind = ("android", "ios")[i]
    return kind, apps[kind], None


def _unfinished_kinds(apps: dict[str, Path], mine: set[str], projects: set[str], unpacked: Path,
                      grey: set[tuple[str, str]] = frozenset()) -> set[str]:  # type: ignore[assignment]
    """The kinds of the unfinished migrations of these apps: the project copied (`projects`: the Gradle root, or
    the zip), and the module, the Android app's Gradle path in `mine` or the iOS app's Xcode file relative to the copy:
    the project's folder, or for a zip the folder it is unpacked into (`unpacked`, where the search began). A record
    without a module matches any app of the project; one of a watch, TV or car app's variant (`grey`: module and
    variant) never does."""
    out = set()
    for v in index.views():
        if v.entry.project not in projects or index.finished(v) or rules.blocked(v) or (
                v.entry.module, v.entry.variant) in grey:
            continue
        kind, module = source_platform.recorded(Migration(v.entry.folder)) or "android", v.entry.module
        top = v.entry.project if os.path.isdir(v.entry.project) else unpacked  # a zip's: unpacked again, elsewhere
        if not module or (module in mine if kind == "android" else Path(os.path.relpath(
                os.path.realpath(apps["ios"]), os.path.realpath(top))).as_posix() == module):
            out.add(kind)  # the iOS app's whole path in its project: never another App.xcodeproj at another depth
    return out


def _finish_left(kind: str, project: Path) -> bool:
    """An unfinished migration of `kind` copied from `project` (its folder, or its zip) whose finish alone is left:
    a Mac set up for the other kind lets it on before Xcode reads the app; _make checks the one it continues."""
    return any(v.entry.project == os.path.realpath(project) and not index.finished(v) and not rules.blocked(v)
               and (source_platform.recorded(m := Migration(v.entry.folder)) or "android") == kind
               and finish.pending(m) is not None for v in index.views())


def _set_up_for(kind: str, path: Path, m: Migration | None = None) -> None:
    """Refuses an app of a kind this Mac's Your apps pick leaves out: setup set nothing up for it (iOS
    apps only: no Android device step). An Android app once _make knows whether it continues `m` (Flutter refused
    first); elsewhere every app is Android's, an iOS one refused before this."""
    if config.source_apps() in ("both", kind):
        return
    if m is not None and finish.pending(m) is not None:
        return  # only its finish (install, final build) left: no device of its source kind is used
    raise config.ConfigError.keyed(f"migrate.not_set_up.{kind}", path=path)


def _unpack(path: Path, dest: Path, migrations_dir: Path) -> None:
    need = 0
    try:
        with zipfile.ZipFile(path) as z:  # a member name that isn't valid UTF-8 raises here
            try:
                members = android.zip_members(z)
            except android.UnsafeZip:
                raise config.ConfigError.keyed("migrate.zip_unsafe", zip=path.name) from None
            if android.needs_name_check():  # extract would rename such a name, or write one case twin over the other
                android.windows_names(i.filename for i in members)
            need, free = android.zip_size(members), shutil.disk_usage(migrations_dir).free
            if need > free - scaffold.SPARE:
                raise config.ConfigError.keyed("migrate.zip_space", zip=path.name,
                                               need=f"{math.ceil((need + scaffold.SPARE) / 1e8) / 10:.1f}",
                                               free=f"{math.floor(free / 1e8) / 10:.1f}")
            dest.mkdir(parents=True)
            for info in members:
                z.extract(info, dest)  # a link member becomes a plain file holding its target: never followed
    except OSError as e:
        if e.errno in scaffold.SPACE:
            free = shutil.disk_usage(migrations_dir).free
            raise config.ConfigError.keyed("migrate.zip_space", zip=path.name,
                                           need=f"{math.ceil((need + scaffold.SPARE) / 1e8) / 10:.1f}",
                                           free=f"{math.floor(free / 1e8) / 10:.1f}") from None
        raise config.ConfigError.keyed("migrate.zip_bad", zip=path.name) from None
    except (zipfile.BadZipFile, UnicodeDecodeError, RuntimeError, NotImplementedError, EOFError, zlib.error):
        raise config.ConfigError.keyed("migrate.zip_bad", zip=path.name) from None


def _safe(text: str) -> str:
    """Text read from the project or the APK (or the AI's words), masked and its control characters escaped: an
    applicationId can't drive the terminal (ESC, OSC). A lone surrogate (a folder name that isn't UTF-8) is escaped
    too: no encoder can print it."""
    return terminal.printable(masking.active().text(text))  # masked first: a cut line can't cut a secret in two


def _menu(title: str, options: list[str], default: int, disabled: Sequence[int] = (), note: str = "") -> int:
    i = terminal.menu(title, options, default=default, disabled=disabled, note=note, esc_cancels=False,
                      timeout=config.question_timeout())
    assert i is not None  # Esc doesn't cancel during migrate
    return i


def _variant(project: Project, identity: Path, apk: Apk | None, name: str, new: bool = False) -> Variant:
    """The app module and variant: the APK's when given, else asked when there are several; the default is the
    newest unfinished migration's of this project. A watch, TV or car app is shown grey, an iOS extension's scheme or
    a Mac app not at all. An extension scheme's unfinished migration is picked all the same (an older harmonify
    offered it; it builds the iOS app itself), but never for `new`, a new migration; a watch, TV, car or Mac app's is
    never (index.unfinished_variant leaves it out). A project with no other app is refused. `name`: the project as the
    menu names a one-module build."""
    variants = list(project.variants)
    resumed = index.unfinished_variant(identity, project.variants)
    kept = None if new else resumed  # continued only: a new migration is never a grey or hidden app's
    pickable = [v for v in variants if v.offer == android.PICK or v == kept]
    pkg = _safe(apk.app_id) if apk else ""
    if apk is not None:
        ios = apk.kind == "ios"
        seen = [v for v in variants if v.offer != android.HIDDEN]  # apk_variants' order: a known ID's match first
        matching = android.apk_variants(variants, apk.app_id) if not ios else (
            [v for v in seen if v.app_id == apk.app_id]
            or [v for v in seen if v.app_id and apk.app_id in ios_project.bundle_ids(project.root, v)]
        ) + [v for v in seen if v.app_id is None]
        if not matching:
            ids = sorted({v.app_id for v in variants if v.app_id})
            raise config.ConfigError.keyed("migrate.ios_app_other" if ios else "migrate.apk_other_app", apk_id=pkg,
                                           app_id=_safe(", ".join(ids)))
        if not (matching := [v for v in matching if v in pickable]):  # the APK of a watch, TV or car app
            raise config.ConfigError.keyed("ios_run.not_iphone" if ios and pickable else "migrate.apk_not_phone"
                                           if pickable else "migrate.no_phone_app", path=identity)
        if len(matching) == 1:
            v = matching[0]
            blocks.say(t("migrate.scheme_from_app", variant=_safe(v.name), app_id=pkg) if ios else
                       t("migrate.variant_from_apk", module=_safe(v.module_shown(name)), variant=_safe(v.name),
                         app_id=pkg))
            return v
        best = index.unfinished_variant(identity, tuple(matching)) or matching[0]  # the APK's own, not another's
        return matching[_menu(t("migrate.app_several" if ios else "migrate.apk_several", app_id=pkg),
                              [_safe(v.shown(name)) for v in matching], matching.index(best))]
    if not pickable:
        raise config.ConfigError.keyed("migrate.no_phone_app", path=identity)
    shown = [v for v in variants if v.offer not in (android.HIDDEN, android.MAC) or v == kept]
    if len(shown) == 1:
        return shown[0]
    grey = [i for i, v in enumerate(shown) if v not in pickable]
    return shown[_menu(t("migrate.pick"), [_safe(v.shown(name)) for v in shown],
                       shown.index(resumed if resumed in pickable else pickable[0]), grey,
                       t("migrate.pick_phones") if grey else "")]


def _read_project(root: Path, shown: Path, marker: Path | None) -> Project:
    if marker is not None:  # an iOS app: Xcode reads its schemes
        if (kind := android.framework(root)) is not None:  # Flutter's or React Native's ios/: only their shell
            raise config.ConfigError.keyed(f"migrate.{kind}.ios", path=shown)
        print(t("migrate.reading_ios"), flush=True)
        project = ios_project.read(root, marker, config.value("ios_device") or "simulator")
    elif (refusal := android.refused(root)) is not None:
        key, module = refusal
        raise config.ConfigError.keyed(key, path=shown, module=module)
    else:
        project = android.read(root)
    if not project.variants:
        raise config.ConfigError.keyed("migrate.no_app_module", path=shown)
    return project


def _make(root: Path, origin: Path | None, apk: Apk | None, staged: Path | None, cont: bool, note: str = "", *,
          ai: str | None = None, marker: Path | None = None, project: Project | None = None,
          into: Own | None = None) -> Start | int:
    """Reads and checks the project, then applies the rules: what to run (a new migration after doctor, the signing
    load and the creation, with `note` printed just before it; or, with `cont`, one of this app's to continue), or
    the exit code when nothing starts. `project`: reused from platform selection so Xcode reads it once."""
    shown = origin or Path(os.path.realpath(root))  # as the record names it: a linked path is the same project
    # by the file system's own names: macOS opens another case of a folder all the same
    theirs_at, given = (host.canonical(into[0]), host.canonical(shown)) if into is not None else (None, None)
    if into is not None and (_under(given, theirs_at) or origin is None and _under(theirs_at, given)):
        # one inside the other (a zip inside the project too): one copy would carry the other, withheld files included
        raise config.ConfigError.keyed("migrate.into_inside", path=into[0], project=shown)
    kind = "android" if marker is None else "ios"
    _fits(apk, kind)  # before Xcode or Gradle reads the project
    if project is None:
        project = _read_project(root, shown, marker)
    mine = cont and any(not index.finished(v) and index.same_app(v.entry, shown, x) for v in index.views()
                        for x in project.variants if x.offer not in android.UNSUPPORTED)  # to go on with
    # with --apk, a variant's computed ID is the APK's (below), so which migration is the app's waits for decide
    if apk is None and config.source_apps() not in ("both", kind) and not mine:
        _set_up_for(kind, shown)  # nothing of this app's to go on with: refused before the variant question
    if cont and apk is None and not mine and (old := index.unsupported_unfinished(shown, project.variants)) is not None:
        raise _unsupported(old.entry.name)
    variant = _variant(project, shown, apk, origin.stem if origin else root.name, not cont)
    if apk is not None and variant.app_id is None:  # computed in code: the APK's is the app's
        blocks.say(t("migrate.ios_id_from_app" if apk.kind == "ios" else "migrate.apk_id_from_apk",
                     apk_id=_safe(apk.app_id)))
        variant = replace(variant, app_id=apk.app_id)
    with terminal.working(t("rules.recording")):
        fingerprint = android.fingerprint(root, config.migrations_dir())
    settings = rules.current(ai)  # a new migration's: --ai, else the `ai` setting
    d = rules.decide(shown, variant, fingerprint, cont=cont, views=index.views())
    if isinstance(d, rules.New) and d.unfinished is None and (r := index.unfinished_variant(
            shown, project.variants)) is not None and r.offer == android.HIDDEN and r.app_id == variant.app_id:
        d = rules.decide(shown, r, fingerprint, cont=False, views=index.views())  # an extension scheme's: --continue's
    command = host.shell_quote(str(shown))
    if isinstance(d, rules.Nothing):
        raise config.ConfigError.keyed("rules.nothing_to_continue", project=command)
    if isinstance(d, rules.Blocked):
        v = d.view
        hint = migrations.hint(v) or ""  # on its own indented lines, as list shows it: the name once per line
        blocks.say(t("rules.newest_blocked", name=v.entry.name), err=True)  # the hint below says why
        blocks.say("  " + hint.replace("\n", "\n  "), err=True)
        copies = [v.entry.folder, v.twin] if v.twin is not None else []
        remove = ", ".join(migrations.remove_command(str(c)) for c in copies) or \
            migrations.remove_command(v.entry.name)
        blocks.say(t("rules.ways_forward", remove=remove, project=command), err=True)
        return 1
    # a Mac set up for iOS apps only goes on with a continue whose finish alone is left, by any name it is given
    _set_up_for(kind, shown, Migration(d.view.entry.folder) if isinstance(d, (rules.Ask, rules.Continue)) else None)
    if isinstance(d, rules.Ask):
        v = d.view
        state, when = t(f"state.{v.state}"), migrations.when(v)
        if d.changed is None:
            # no fingerprint: made before them; one recorded but its file list gone or damaged
            title = t("rules.changed_lost" if v.entry.fingerprint else "rules.changed_unknown", name=v.entry.name,
                      state=state, when=when)
        else:
            files = ", ".join(_safe(f) for f in d.changed[:3])
            if len(d.changed) > 3:
                files += " " + t("rules.more", n=len(d.changed) - 3)
            title = t("rules.changed_ask_one" if len(d.changed) == 1 else "rules.changed_ask", name=v.entry.name,
                      state=state, when=when, n=len(d.changed), files=files)
        # the choice decides the AI, so the consent follows it; the menu itself changes nothing
        if _menu(title, [t("rules.choice_continue", name=v.entry.name), t("rules.choice_new")], 0) == 0:
            return _continued(v.entry, settings, shown, apk, ai)
        d = rules.New()
        _set_up_for(kind, shown)  # a new Android one needs the Android device step
    if isinstance(d, rules.Continue):
        v = d.view
        return _continued(v.entry, settings, shown, apk, ai, t("rules.start_over", project=command))
    if apk is not None and apk.kind == "ios":  # where a new migration's original runs: the setting, as it records
        ios_given.fits(apk.platform, str(config.value("ios_device") or "simulator"))
    # --continue answered "start a new one": a new migration copies the project, here with the migrations folder
    if _under(migrations_dir := Path(os.path.realpath(config.migrations_dir())), root):
        key = "migrate.contains_migrations" + (".windows" if sys.platform == "win32" else "")  # no other folder there
        raise config.ConfigError.keyed(key, folder=migrations_dir, path=root)
    if d.unfinished is not None:  # left as it is: said how to continue it instead
        blocks.say(t("rules.new_beside", name=d.unfinished.entry.name,
                     command=migrations.continue_command(d.unfinished.entry.folder)))
    if not _consented(ai_backend.get(str(settings["ai"]))):
        return 1
    _ask_fast(ai_backend.get(str(settings["ai"])))  # a new migration's alone, once it is to start
    ios = marker is not None
    refused = _checks(str(settings["ai"]), config.migrations_dir(), "ios" if ios else config.get("android_device")[0],
                      also=() if apk or ios else _build_parts(root), build_root=None if apk or ios else root)
    _bundletool(apk)
    settings |= rules.current(str(settings["ai"]))  # a Java the checks just installed included
    asks = {"app": project.label or shown.name, "app_id": into[1] if into else variant.app_id or ""}
    theirs = _own_signing(*into[:2]) if into else None  # the project's own signing files, when they work
    if into and not into[2] and _menu(t("migrate.into_check_ask"), [t("migrate.into_check_all"),
                                                                   t("migrate.into_check_skip")], 0) == 1:
        into = (*into[:2], True)  # as --skip-existing, which answers it ahead of time
    provider = ai_backend.get(str(settings["ai"])).provider
    sign = _signing(theirs.as_run() if theirs else {}, asks, provider)
    if theirs is not None and sign.trouble is not None:  # they don't pass the full check: harmonify's own files sign
        blocks.say(t("migrate.into_signing_unusable"))
        theirs, sign = None, _signing({}, asks, provider)
    key_ok = _danger(ai_backend.get(str(settings["ai"])), None)  # asked for every new migration
    _acknowledged(ai_backend.get(str(settings["ai"])))
    # the service settings question needs what the project holds; create() scans its copy again with the answer
    scanned = withhold.scan(root, allow_service=False)
    answers, accounts = start_questions.ask_new(ai_backend.get(str(settings["ai"])).provider, scanned)
    repo_state, repo_given = (None, {}) if apk or ios else start_questions.ask_repositories(root, project.label
                                                                                             or shown.name, {})
    if repo_state:
        answers["repositories"] = repo_state
    if note:
        blocks.say(note)
    started = time.monotonic()
    # no profile chosen yet: the template's bundle name until the signing pause records one (phones.Phones._record)
    bundle, chosen = (sign.choice.bundle, sign.choice.as_run()) if sign.choice else (scaffold.TEMPLATE_NAME, {})
    with terminal.working(t("migrate.copying_into" if into else "migrate.copying")) \
            if staged is None or into else contextlib.nullcontext():
        m, record = scaffold.create(project, variant, apk.path if apk else None, bundle, staged=staged,
                                    origin=origin, run=settings | chosen, answers=answers,
                                    platform="ios" if ios else "android", into=into[0] if into else None,
                                    own_signing=theirs is not None, skip_existing=bool(into and into[2]))
    _took["copied"] = time.monotonic() - started
    if refused:  # the Android build's fallback, from its first moment (the build is skipped)
        layout.write_record(m, record := record | {"android_build": _licence_fallback(refused)})
    if key_ok:
        layout.write_record(m, record := record | {"key_ok": key_ok})
    if apk is not None or not refused:  # a refused licence already said the run uses the source code only
        terminal.answered(t("start.done.original"), _safe(terminal.short_path(apk.path)) if apk else t("start.done.built"))
    terminal.answered(t("start.done.folder"), _safe(terminal.short_path(m.folder)))
    for line in _withheld_lines(record) + _into_lines(record, theirs is not None):
        blocks.say(line)
    if accounts:  # after create, which recorded "given": a kill between asks again at the next start
        start_questions.put(str(record["id"]), accounts)
    start_questions.put_repositories(str(record["id"]), {}, repo_given)
    return m, record, sign, None, accounts, False, None, None


WITHHELD_SHOWN = 10


def _own_signing(project: Path, bundle: str) -> signing.Choice | None:
    """Asks to sign with the signing files the customer's HarmonyOS project names, when it names any; None for a
    no, or when they can't be used here (said)."""
    if not own_project.names_signing(project) or not terminal.confirm(
            t("migrate.into_signing_ask"), default=True, esc_cancels=False, timeout=config.question_timeout()):
        return None
    if (choice := own_project.own_signing(project, bundle)) is None:
        blocks.say(t("migrate.into_signing_unusable"))
    return choice


def _into_lines(record: dict[str, object], own_signing: bool) -> list[str]:
    """What a migration into the customer's own HarmonyOS project says at its start: the project, whose signing
    files sign, a bundle name that gave way to the signing profile's, and what its copy leaves out."""
    if (own := own_project.into(record)) is None:
        return []
    terminal.answered(t("start.done.into"), _safe(terminal.short_path(Path(str(own.get("project"))))))
    lines = [t("migrate.into_signing_own")] if own_signing else []
    if own.get("skip_existing") is True:
        lines.append(t("migrate.into_skips"))
    if (names := own_project.renamed(record)) is not None:
        lines.append(_safe(t("migrate.into_bundle_changed", old=names[0], new=names[1])))
    withheld = own.get("withheld")
    if isinstance(withheld, list) and withheld:
        shown = ", ".join(map(str, withheld[:WITHHELD_SHOWN]))
        if (more := len(withheld) - WITHHELD_SHOWN) > 0:
            shown += " " + t("migrate.withheld_more", n=more)
        lines.append(_safe(t("migrate.into_withheld", files=shown)))
    replaced = own.get("replaced")
    if isinstance(replaced, list) and replaced:
        lines.append(_safe(t("migrate.into_values", files=", ".join(map(str, replaced[:WITHHELD_SHOWN])))))
    return lines


def _withheld_lines(record: dict[str, object]) -> list[str]:
    """What was kept out of the AI's copy: the files, then the properties files whose values were replaced."""
    w = record.get("withheld") if isinstance(record.get("withheld"), dict) else {}
    files, count = w.get("files") or [], w.get("count") or 0  # type: ignore[union-attr]
    replaced = w.get("replaced") or []  # type: ignore[union-attr]
    lines = []
    if files:
        shown = ", ".join(map(str, files[:WITHHELD_SHOWN]))
        if (more := max(int(count), len(files)) - min(len(files), WITHHELD_SHOWN)) > 0:
            shown += " " + t("migrate.withheld_more", n=more)
        lines.append(_safe(t("migrate.withheld", files=shown)))
    if replaced:
        shown = ", ".join(f"{p} ({', '.join(n)})" for p, n in replaced[:WITHHELD_SHOWN])
        if len(replaced) > WITHHELD_SHOWN:
            shown += " " + t("migrate.withheld_more", n=len(replaced) - WITHHELD_SHOWN)
        lines.append(_safe(t("migrate.values_withheld", files=shown)))
    return lines


def _continued(entry: Entry, settings: dict[str, object], shown: Path, apk: Apk | None, ai: str | None,
               *after: str) -> Start | int:
    """A project's migration the rules continue: on its own AI, or on --ai's from now on; `after`: lines said after
    its own."""
    if fix.interactive(Migration(entry.folder)):  # interactive work left open: its own path, as by the name
        return _continue(entry, INTERACTIVE, ai, shown, apk)
    switch = _switch_to(entry.folder, ai)
    if not _consented_to(entry.folder, switch):
        return 1
    blocks.say(t("rules.continuing", name=entry.name))
    for line in [] if switch else _differences(entry.folder, settings):  # a switch: the reconcile says it
        blocks.say(line)
    for line in after:
        blocks.say(line)
    return _opened(entry, settings, shown, apk, switch=switch)


def _differences(folder: Path, settings: dict[str, object]) -> list[str]:
    """A continue's lines: the AI it keeps (what the reconcile will really run with, a refused model already replaced:
    the reconcile says that one), when it differs from today's settings. The tools and Java are said by the
    reconcile, which also records the change; the signing files are signing.choose's."""
    try:
        m, record = layout.open(folder)
    except config.ConfigError:  # the open that follows says why
        return []
    recorded = record.get("run")
    if not isinstance(recorded, dict):  # made before run settings: it ran with today's
        return []
    lines = []
    kept = rules.kept_ai(m, recorded)[0]
    try:
        kept["login"] = ai_backend.of({"run": kept}).login_kind(None)  # today's live kind for the AI it keeps
    except config.ConfigError:
        kept["login"] = ""
    if params := rules.ai_change(kept, settings):
        lines.append(t("rules.ai_kept", name=m.name, **params))
    if recorded.get("login") and (params := rules.ai_change(recorded, kept)) and recorded.get("login") != kept["login"]:
        lines.append(t("rules.ai_changed", **params))  # the AI tool signs in another way than last time
    return lines


def _ios_device_lines(m: Migration | None) -> list[doctor.Line]:
    """The Simulator's runtimes, which an iPhone migration (the kind kept from its start) never needs."""
    from harmonify.ios.build import ios_kind

    try:
        kind = ios_kind(layout.open(m.folder)[1]) if m is not None else config.value("ios_device") or "simulator"
    except config.ConfigError:
        kind = "simulator"
    return [] if kind == "iphone" else doctor.simulator_lines()


def _checks(ai: str | None, migrations_dir: Path, kind: str | None, m: Migration | None = None,
            also: tuple[str, ...] = (), build_root: Path | None = None, *, majors: tuple[int, ...] = (),
            keep: bool = False) -> str | None:
    """5 GB free on every disk the run writes to (the migration `m` lives in `migrations_dir`, or will), Android's
    tools and the Java offer, then doctor's blocking checks (the AI tool's for this migration's AI); a low disk and
    every ✗ are printed together with their fixes, one refusal, and stop migrate before anything is made. On a low
    disk nothing is downloaded. `kind`: Android device, iOS, or None for a read-only code check. `also`: the Android
    build's missing parts; `build_root`: the project the original app's build builds (its Gradle and Java sizes asked
    too, with `majors` a fallback recorded); `keep`: a continue whose build fell back for a licence or a download,
    where a "no" keeps that fallback. Returns the licence only the build needs that the user refused, or DECLINED."""
    with terminal.working(t("migrate.checking")):  # erased for its ✓ line when nothing was asked or said meanwhile
        started = time.monotonic()
        low = disk.low(agent_loop.disks(migrations_dir) if kind is not None
                       else [migrations_dir, config.config_path(), Path.home()])
        refused = None
        if kind is None:
            lines = doctor.inspection_checks(ai)
        else:
            if not low:  # a low disk is refused below, with the other checks: no download onto it first
                _harmonyos_tools()
                refused = None if kind == "ios" else _android_tools(kind, also)
                if not refused and (also or build_root is not None) and not _build_sizes(also, build_root, majors, keep):
                    refused = DECLINED
                _java_offer()
                _warm_up(ai)
            lines = doctor.start_checks(ai, kind) + (doctor.xcode_lines() + _ios_device_lines(m) if kind == "ios" else [])
    _took["checked"] = time.monotonic() - started
    if (failures := [line for line in lines if line.mark == "fail"]) or low:
        _blocked(failures, [[t("disk.low_start", path=migrations.home_short(path), free=migrations.gb(free),
                               need=_need(free)), *_free_up(path, free, m)[1:]] for path, free in low], ai)
    terminal.answered(t("start.done.computer"), t("start.done.ready"))
    doctor_cli.print_lines(lines)  # its warnings
    return refused


def _harmonyos_tools() -> None:
    """A tools folder that lost its links isn't repaired: it is named, and the zip asked for (setup
    takes its path; harmonify never looks in Downloads). Nothing found: doctor's tools ✗ says which file to download."""
    try:
        found = huawei.find()
    except config.ConfigError:  # doctor says why
        return
    problems = [huawei.check(tl) for tl in found]
    if found and not all(problems):
        return
    for tl, ps in zip(found, problems):
        if any(p.key in ("tools.npm", "tools.npm.windows") for p in ps):
            blocks.say(t("huawei.links_lost" if sys.platform != "win32" else "huawei.incomplete", path=tl.root))
            break


def _no_box(ai: str | None = None) -> int | None:
    """1, after saying why and the exact fix, when harmonify's sandbox can't start on this computer, or that of the
    AI `--ai` names; else None. Without `--ai` the migration's own AI isn't known yet (a continue keeps its own): the
    start checks check its sandbox (doctor.start_checks), and every session again."""
    try:
        ai_backend.box_ready(driver=ai_backend.get(ai).driver if ai else "")
    except config.ConfigError as e:
        blocks.say(t(e.key, **e.params), err=True)
        return 1
    return None


def _warm_up(ai: str | None) -> None:
    """Last of the start checks (Claude runs): the build home is warmed with the tools found unless its marker names
    them, and only with a fitting Java (else doctor's Java row speaks). A failure ends migrate."""
    try:
        b = ai_backend.get(ai or config.get("ai")[0])
        tl = huawei.tools(config.harmonyos_tools_dir())
        jdk = java.fitting(java.find(), java.tools_version(tl.root))
    except config.ConfigError:  # doctor says why
        return
    if jdk is None or huawei.check(tl) or huawei.warmed(tl, b):
        return
    blocks.say(t("huawei.warming"))
    try:
        huawei.warm(tl, b)
    except huawei.WarmFailed as e:
        blocks.say(t(e.key, detail=e.detail, **huawei.DOWNLOAD_SITES), err=True)
        raise SystemExit(1) from None


DECLINED = "declined"  # _checks' refusal for a continue that kept its build's fallback (no licence id)


def _build_sizes(also: tuple[str, ...], root: Path | None, majors: tuple[int, ...] = (), keep: bool = False) -> bool:
    """The size questions for the Android build (none with auto_download on): its SDK parts, then the Gradle
    distribution and the Java majors it needs that aren't here (the build downloads them without asking again). A "no"
    ends migrate for a new migration; on a continue whose build fell back for a licence or a download (`keep`) it
    keeps that fallback and the migration goes on without the build: False."""

    def ask(question: str) -> bool:
        return bool(terminal.confirm(question, default=True, esc_cancels=False, timeout=config.question_timeout()))

    try:
        if android_sdk.offered(also) is None:  # the build falls back before it downloads anything: nothing to ask
            return True
        android_sdk.ask_size(also, ask=ask)
        tools: list[toolchain.Tool] = []
        if root is not None and config.get("auto_download")[0] != "on":
            with contextlib.suppress(config.ConfigError, ValueError, OSError):  # unreachable now: the build says why
                tools = build.early_downloads(root, majors)
        for tool in tools:
            if not ask(t("download.ask", what=tool.what(), size=toolchain.size(tool.size, up=True),
                         folder=toolchain.tools_dir())):
                raise toolchain.Declined
    except toolchain.Declined:
        if keep:
            blocks.say(t("fallback.notice", why=t("fallback.why.parts")))
            return False
        blocks.say(t("android.no"), err=True)
        raise SystemExit(1) from None
    except config.ConfigError as e:
        blocks.say(terminal.error_text(e), err=True)
        raise SystemExit(1) from None
    return True


def _build_parts(project: Path | None, record: dict[str, object] | None = None) -> tuple[str, ...]:
    """The Android SDK parts the project's build needs (read from its files) that neither SDK the build would use
    holds; plus, on a continue whose build fell back for a licence, the parts that licence covers (they may have come
    from a build failure, so they aren't in the files). The caller passes no project when the build won't run."""
    if project is None:
        return ()
    recorded = build.recorded_parts(record or {})
    try:
        found = needs.read(project).packages
    except android.Linked as e:  # read as empty, it would build the wrong module list
        raise config.ConfigError.keyed("build.linked", file=e.file) from None
    except OSError:
        found = frozenset()
    try:
        toolchain.tools_dir()  # harmonify's own SDK lives there
    except config.ConfigError:  # a tool folder setting harmonify refuses: the checks after say so, with its fix
        return ()
    # together: a recorded part the user's SDK lacks switches the build to harmonify's own, which then needs all
    return tuple(android_sdk.build_sdk([*found, *recorded])[1])


def _licence_ends(refused: str | None, record: dict[str, object]) -> bool:
    """A licence only the build needs, refused by the start checks on a build that never started: the run records the
    licence fallback, so the build doesn't run."""
    return bool(refused) and refused != DECLINED and not isinstance(record.get("android_build"), dict)


def _licence_fallback(licence: str) -> dict[str, object]:
    return {"outcome": "source-only", "why": "licence", "licence": licence}


def _android_tools(kind: str, also: tuple[str, ...]) -> str | None:
    """Google's licence for everything this run installs, each shown in full and asked with no
    default and no timeout, then the device's Android tools downloaded. A "no" for a device part ends migrate before
    anything is made; one for a licence only the build needs is said, and returned."""
    hint = [t("android.phone_hint")] if kind == "emulator" else []
    try:
        if not android_sdk.device_parts(kind) and not android_sdk.missing(also):
            return None
        if failures := doctor.early_failures(kind):  # nothing is downloaded for a computer these refuse anyway
            _blocked(failures)

        def ask(question: str) -> bool:
            return bool(terminal.confirm(question, default=True, esc_cancels=False, timeout=config.question_timeout()))

        refused = android_sdk.prepare(kind, ask=ask, ask_licence=_licence_question, also=also)
    except toolchain.Declined:
        blocks.say("\n".join([t("android.no"), *hint]), err=True)
        raise SystemExit(1) from None
    except config.ConfigError as e:
        blocks.say("\n".join([terminal.error_text(e), *hint]), err=True)
        raise SystemExit(1) from None
    if refused:
        blocks.say(t("android.licence_build_declined", id=refused))
    return refused


def _licence_question(lic: android_sdk.Licence, short: bool = False) -> bool:
    """Google's licence in full, in English as Google wrote it (its control characters escaped), and the question:
    no default, no timeout. `short` (setup's screens): one line and Accept / No, the same licence text behind `?`."""
    text = "\n".join([f"---- {lic.id} ----", *(terminal.printable(line) for line in lic.text.strip().splitlines()),
                      "----"])
    if short:
        return terminal.menu("", [t("android.licence.accept"), t("term.no")], default=None, esc_cancels=False,
                             why=[t("android.licence.short")], more=text, more_item=t("android.licence.read")) == 0
    blocks.say(t("android.licence.intro"))
    print(text, flush=True)
    return bool(terminal.confirm(t("android.licence.ask", id=lic.id), default=None, esc_cancels=False))


def _blocked(failures: list[doctor.Line], low: list[list[str]] | None = None, ai: str | None = None) -> None:
    """Doctor's ✗ lines under their areas, then each low disk's lines, and one count of both."""
    doctor_cli.print_areas(failures, ai)  # the migration's AI
    for lines in low or []:
        blocks.say("\n".join(lines), err=True)
    print("\n".join(blocks.status("✗", t("migrate.blocked", n=len(failures) + len(low or [])))), file=sys.stderr)
    raise SystemExit(1)


def _bundletool(apk: Apk | None) -> None:
    """An App Bundle given: bundletool, which makes it into one APK at the save, downloaded first (asked, as the
    checks' downloads are, after them: the disk and Java checked)."""
    if apk is None or not android_given.bundle(apk.path):
        return

    def ask(question: str) -> bool:
        return bool(terminal.confirm(question, default=True, details=t("download.why_bundletool"), esc_cancels=False,
                                     timeout=config.question_timeout()))

    try:
        toolchain.install(bundletool.tool(), ask=ask)
    except toolchain.Declined:
        raise config.ConfigError.keyed("migrate.aab_declined", path=apk.path) from None


def _java_offer() -> None:
    """When no Java on this computer fits the HarmonyOS tools, Temurin 21 is offered instead of doctor's ✗; it
    fits every HarmonyOS tools version. The question is timed and defaults to Yes: it is needed to go on, and deletes
    nothing."""
    try:
        tools = java.tools_version(config.harmonyos_tools_dir())
        found = java.find()
    except config.ConfigError:  # doctor says why
        return
    if tools is None or (fit := java.fitting(found, tools)) is not None and java.usable(fit):
        return  # unknown tools: doctor's tools check comes first
    if failures := doctor.early_failures():  # nothing is downloaded for a computer these refuse anyway
        _blocked(failures)
    need = "/".join(map(str, java.need(tools)))
    # one fits but the sandbox can't read it (Windows: an administrator's): harmonify's own instead, said calmly
    blocks.say(t("java.box_own", path=fit.home, major=21) if fit else t("java.no_fit", tools=tools, need=need))

    def ask(question: str) -> bool:
        return bool(terminal.confirm(question, default=True, details=t("download.why_java"), esc_cancels=False,
                                     timeout=config.question_timeout()))

    try:
        toolchain.install(temurin.latest(21), ask=ask)
    except toolchain.Declined:
        raise config.ConfigError.keyed("java.declined", need=need) from None
    except config.ConfigError as e:  # offline, a full disk: the Java the user may have is the other way on
        blocks.say(terminal.error_text(e), err=True)
        tools_dir_refused = e.key == "config.tools_dir_space" or e.params.get("what") == "tools_dir"
        if e.key != "download.busy":  # waiting longer is the way on there
            # Windows: the tool folder can't be changed, so only the Java hint is a way on
            refix = tools_dir_refused and sys.platform != "win32"
            blocks.say(t("config.tools_dir_fix" if refix else "java.set_home_hint"), err=True)
        raise SystemExit(1) from None


def _need(free: int) -> str:
    """What brings the disk to doctor's recommended free space, not just back to the floor, which a growing build
    would cross again within minutes: 3.2 GB free asks for 6.8."""
    return f"{-(-max(doctor.FREE_GB * 10**9 - free, 0) // 10**8) / 10:.1f}"


def _cache_frees(device: int | None) -> int:
    """What harmonify cache clean would free on the disk `device`: 0 when the tool folder is on another disk."""
    from harmonify import cache

    try:
        if device is None or disk.device(toolchain.tools_dir()) != device:
            return 0
        return sum(r.size for r in cache.inventory() or [] if r.freeable)
    except (config.ConfigError, OSError):  # a broken setting or index: the other ways to free space still show
        return 0


def _free_up(path: Path, free: int, m: Migration | None) -> list[str]:
    """How much to free on the disk of `path`, first what harmonify cache clean frees there, then the migrations
    there that removing would free, largest first:
    `m` (this migration) says what removing it loses, a finished one that it deletes the migrated project."""
    views = {v.entry.folder: v for v in index.views() if v.state not in ("missing", "unavailable")}
    here = disk.device(path)
    lines = ["  · " + t("disk.first_clean", free=toolchain.size(n))] if (n := _cache_frees(here)) else []
    for folder, size in disk.sizes(f for f in views if disk.device(f) == here):
        v, name = views[folder], host.shell_quote(views[folder].entry.name)
        key = "end.disk_this" if m is not None and folder == m.folder else \
            "end.disk_finished" if index.finished(v) else "end.disk_line"
        lines.append("  · " + t(key, name=name, size=f"{migrations.gb(size)} GB"))
    return [t("end.disk_free_how", need=_need(free)), *lines]


def _signing(run: object, record: dict[str, object], provider: str) -> signing.Ready:
    """Before the screen: retired signing files deleted, then the files this migration signs with, from its recorded
    run settings ({} for a new one), with their passwords and the full check. In "a profile for each app" mode a
    migration without its profile asks for it first. A problem isn't an exit: the run
    waits for it in a pause, before any long work."""
    signing.sweep_leftovers()
    signing.sweep_retired()
    run = dict(run) if isinstance(run, dict) else {}
    first = signing.choose(run, ())
    if signing.mode() == "per_app" and isinstance(first, signing.Trouble) and first.problem == "profile_missing":
        if (given := _profile_at_start(record, provider, run.get("bundle"))) is not None:
            run |= given.as_run()
    return signing.ready(run)


def _profile_at_start(record: dict[str, object], provider: str, bundle: object = None) -> signing.Choice | None:
    """In "a profile for each app" mode: the profile given before for this app (a new migration of it again) as the
    default answer, else "give it now?", timed: no answer is "later" (the run waits for it in a pause). A recorded
    `bundle` (a migration made before profiles per app) is kept."""
    key = signing.key_facts((signing.state() or {}).get("key"))
    if key is None:  # no signing files: the signing pause asks for them
        return None
    app, app_id = str(record.get("app") or ""), str(record.get("app_id") or "")
    if (earlier := _earlier_profile(key, app_id, bundle)) is not None and terminal.confirm(
            t("migrate.profile_offer", bundle=earlier.bundle, file=earlier.name, date=signing.day(earlier.not_after)),
            default=True, esc_cancels=False, timeout=config.question_timeout()):
        return signing.Choice(key.kid, earlier.pid, earlier.bundle)
    if terminal.menu(t("migrate.profile_ask", app=app), [t("migrate.profile_now"), t("migrate.profile_later")],
                     default=1, esc_cancels=False, timeout=config.question_timeout()) != 0:
        return None
    serial, udid = signing_flow.harmony_phone(provider=provider) or (None, None)
    p = signing_flow.give_profile(key, bundle=bundle if isinstance(bundle, str) and bundle else None, udid=udid,
                                  serial=serial, hint=app_id or None)
    return signing.Choice(key.kid, p.pid, p.bundle) if p is not None else None


def _earlier_profile(key: signing.Key, app_id: str, bundle: object = None) -> signing.Profile | None:
    """The newest usable profile for `key` given for this app before: its ID as the bundle name, or the profile an
    earlier migration of it signed with; only for a recorded `bundle` when there is one."""
    if not app_id:
        return None
    pids: set[str] = set()
    with contextlib.suppress(config.ConfigError):  # the index unreadable: by bundle name only
        pids = {v.entry.profile for v in index.views() if v.entry.app_id == app_id and v.entry.profile}
    return next((p for p in signing.saved_profiles() if (p.bundle == app_id or p.pid in pids)
                 and (not bundle or p.bundle == bundle) and not signing.quick_check(key, p)), None)


def _key_ok(b: ai_backend.Backend, login: ai_backend.Login) -> str:
    """The danger question's yes as recorded for `login`: "<ai>:<kind>", with the host and model of a custom service."""
    return f"{b.name}:{login.how}" + (f":{b.provider}:{b.service.model}" if b.name == "custom" else "")  # type: ignore[attr-defined]


def _danger_due(b: ai_backend.Backend, recorded: object) -> bool:
    """Whether `_danger` would ask now."""
    login = b.live()
    return login.how in ai_backend.KEY_KINDS and recorded != _key_ok(b, login)


def _danger(b: ai_backend.Backend, recorded: object, question: str | None = None) -> str | None:
    """The danger question for a pay-per-use key login, before the first round of a migration: asked for a
    new migration (`recorded` None) and when the live kind differs from the yes `recorded`. Returns the yes to record
    ("<ai>:<kind>"), None when nothing is asked. No, or no terminal to ask in: stops with how to use the subscription
    instead: migrate's block, the cost as a warning and the way to a subscription behind `?`. `question`: setup's own
    one-text wording, with no migration yet."""
    if not _danger_due(b, recorded):  # the one rule, which the interactive list's sort asks too
        return None
    login = b.live()
    custom = b.name == "custom"  # the customer's own AI service: asked again for another host or model
    ok = _key_ok(b, login)
    source = t("ai.key_source.env", name=login.name) if login.source == "env" else \
        t(f"ai.key_source.{login.source or 'saved'}", tool=b.tool)
    fix = t("ai.key_fix.custom") if custom else t("ai.key_fix.managed", tool=b.tool) if login.source == "managed" else \
        t("ai.key_fix.setting", key=f"{b.name}_login") if login.both else \
        t("ai.key_fix.own", tool=b.tool, command=b.customer_login_text())
    if not terminal.is_interactive():
        raise config.ConfigError.keyed("ai.key_danger.stopped", fix=fix)
    if custom:
        how = b.how_words(login.how)
        yes = terminal.confirm(t("ai.custom.danger.ask"), default=False, esc_cancels=False, details=fix,
                               warn=[t("ai.custom.danger.warn", how=how), t("ai.custom.danger.untested"),
                                     *([] if b.service.images else [t("ai.custom.danger.images")])],  # type: ignore[attr-defined]
                               done=t("ai.key_danger.done"), answers=(t("ai.custom.danger.done.yes"), t("term.no")))
    elif question is not None:
        yes = terminal.confirm(t(question, tool=b.tool, source=source, fix=fix), default=False, esc_cancels=False)
    else:
        yes = terminal.confirm(t("ai.key_danger.ask"), default=False, esc_cancels=False, details=fix,
                               warn=[t("ai.key_danger.warn", tool=b.tool, source=source)],
                               done=t("ai.key_danger.done"), answers=(t("ai.key_danger.done.yes"), t("term.no")))
    if yes is not True:
        raise config.ConfigError.keyed("ai.key_danger.stopped", fix=fix)
    return ok


def _run(m: Migration, record: dict[str, object], sign: signing.Ready, prepare: Callable[[], list[str]] | None,
         accounts: list[Account] | None = None, apk_pending: bool = False, step3: bool | None = None,
         left: finish.Pending | None = None, view: issues_screen.View | None = None) -> int:
    # a copied folder is never continued; neither copy goes on until one is gone
    if (other := index.twin(index.add(m, record))) is not None:
        raise config.ConfigError.keyed("hint.duplicate", name=m.name, path=m.folder, other=other)
    # the run's phones, while the user is there: questions inline, before the screen. A finish that is left needs no
    # Android device, and the HarmonyOS phone only for its install
    # the run's build makes the original app: matched as for an APK. `step3`: a continue's start decided, since
    # prepare() reopens a build, ends one again, or saves an --apk only at the run's start, after this reads the record
    builds = left is None and (build.pending(m, ai_backend.record(m)) if step3 is None else step3)
    if left is not None and left.step == "check":
        devices = phones.Phones("", "")
    elif left is not None and left.step == "step8":
        devices = phones.Phones(os.environ.get("HARMONIFY_SERIAL", ""), "emulator")
    else:
        has_app = left is None and (apk_pending or builds or bool(agent_loop.original_source(m, record, "x")))
        known = config.phones()["android"]
        devices = phones.start(m, record, has_app, sign)
        # no line for the HarmonyOS phone, nor for an Android phone confirmed just now: their question's line said it
        if has_app and devices.source and (devices.source in known or devices.source not in config.phones()["android"]):
            terminal.answered(t("start.done.android"),
                              t("start.done.emulator") if devices.source == "emulator" else devices.source)
    sign = devices.sign or sign  # the start's "fix it now" may have given a profile
    app = record.get("app")
    state = State(m, app if isinstance(app, str) else "", _took.get("checked"), _took.get("copied"))
    try:  # a stop from here on (even at the start's PIN question) sets the screens back
        if left is None:  # a finish uses the phone only for its install: no screen kept on, no PIN asked about
            state.notices += devices.start_screens()  # right after the device check: kept on, a PIN asked about
            # then an app with this app's ID that harmonify didn't install, on each phone
            runs = bool(agent_loop.original_source(m, record, "x"))  # no Android question for an app never installed
            state.notices += devices.ask_replace({"harmonyos": sign.choice.bundle if sign is not None and sign.choice
                                                  else "", "android": agent_loop._package(m) if runs else ""})
        if view is not None:
            return _live(m, record, sign, prepare, accounts or [], builds, devices, state, left, view)
        return _live(m, record, sign, prepare, accounts or [], builds, devices, state, left)
    finally:  # a stop or an error before the run took over (whose end sets them back itself): set back here
        devices.set_back(record=False)


def _live(m: Migration, record: dict[str, object], sign: signing.Ready, prepare: Callable[[], list[str]] | None,
          accounts: list[Account], builds: bool, devices: phones.Phones, state: State,
          left: finish.Pending | None = None, view: issues_screen.View | None = None) -> int:
    """migrate's live screen and the run under it, then the end screen. `view`: the interactive fix mode's screen
    in the live screen's place, and its steps for the run (left None: a finish that a stop left runs as any other)."""
    _ring_on_questions(m.name, state)
    if left is not None:
        state.source = ""  # no original app in a finish: the run sets it
    else:
        from harmonify.ios.build import ios_kind

        source = ios_kind(record) if state.platform == "ios" else devices.source  # "simulator" or "iphone"
        state.source = source if builds else agent_loop.original_source(m, record, source)  # set again
    if builds:
        state.add_build()
    if state.source and record.get("source_apk") is not True:  # its install comes first: not running yet
        state.steps["original"] = Step()
    if left is not None:
        state.steps["migrating"] = Step("done")
        state.heard = True  # only the finish is left: no round would give the AI what is typed
    state.activity.devices = lambda: (state.source, devices.hm)  # as they are when an action happens
    kept = record.get("withheld") if isinstance(record.get("withheld"), dict) else {}
    state.activity.withheld = frozenset(map(str, kept.get("files") or ()))  # type: ignore[union-attr]
    # the record keeps only the first of very many: then a name can't be told from a withheld one
    count = kept.get("count")  # type: ignore[union-attr]
    state.activity.all_withheld = not isinstance(count, int) or count <= len(state.activity.withheld)
    b = ai_backend.of(record)
    run = record.get("run") if isinstance(record.get("run"), dict) else {}
    login = run.get("login") if run.get("login") in ai_backend.LOGINS else b.login_kind(m)  # type: ignore[union-attr]
    if login in ai_backend.KEY_KINDS:  # the footer's billing line and the AI tool's cost estimate
        state.billing, state.tool = b.provider, b.tool
        state.priced = b.name != "custom"  # the tool's estimate is at its maker's prices, not another service's
        state.recost()
    tool_version = b.version() or "?"  # the version doctor checked: run-start records it
    # hosts reached directly, the emulator's missing bypass list, an untrusted download server: said before the long
    # work. The repository hosts: those original/'s Gradle files name (never the agent-writable build copy's). Before
    # the stop handler: Ctrl+C during these probes is a plain stop (cli.stopped, exit 130)
    if left is None:
        gradle = builds and m.original.is_dir() and state.platform == "android"
        state.notices += network.before_run(repos.hosts(m.original) if gradle else (),
                                            state.source == "emulator")
    agent_loop._handle(agent_loop._stop_on_signal)  # a stop under the screen ends in order, from its first moment
    mask = build_mask(m, record, sign.signer, accounts)
    steps = None
    if view is not None and left is None:
        view.state, view.steps = state, interactive.Steps(m)
        state.typing = False  # its own box, one per issue
        steps = view.steps
        shown = screen.Live(lambda width, height, notice: issues_screen.frame(view, width, height, notice),
                            t("issues.ctrl_c"), view.key,
                            lambda width, rows: issues_screen.frame(view, width, rows, None, asking=True),
                            lambda width: [(100, issues_screen._keys(view, width, True))], leave=view.stop,
                            more_keys=True, fast=lambda: turns(state))
    else:
        shown = screen.Live(lambda width, height, notice: frame(state, width, height, notice), t("screen.ctrl_c"),
                            state.key, lambda width, rows: frame(state, width, rows, None, asking=True),
                            lambda width: _footer(state, width, asking=True), more_keys=True,  # Tab: say it later
                            fast=lambda: turns(state))
    began, fix_before = time.time(), fix.active(m) is not None
    # active around the screen, the run and the end screen, which can quote the AI's last result
    with masking.activate(mask):
        try:  # the screen covers the run-lock wait, the run and the report after it
            with shown as state.live, _kept_awake(state):
                try:
                    outcome = agent_loop.run(m, record, sign.signer, sign.choice.bundle if sign.choice else "",
                                             prepare, state, accounts=accounts, mask=mask, phones=devices, backend=b,
                                             tool_version=tool_version, left=left, steps=steps)
                finally:  # a late signal can't cut the screen's closing short
                    try:
                        agent_loop._quiet()
                    except agent_loop.Stopped:  # signal.signal runs a pending handler first
                        agent_loop._quiet()
        except agent_loop.Stopped as e:  # before the run took over: the user just typed the command, no ring
            outcome = (e.reason, "")
        else:
            if steps is None or outcome[0] != "done":  # leaving the interactive mode: the customer is there
                _ring_at_end(state, outcome)
        state.notices += devices.set_back(record=False)  # a stop before the run took its lock: said here
        with contextlib.suppress(OSError):  # a closed window: the end screen goes nowhere
            w = blocks.columns()  # a terminal's: the visible screen cleared first; else a blank line apart from the rest
            lines = end_screen(state, outcome, devices, w, issues_screen.this_time(m, began) if steps is not None else "")
            print(("\x1b[H\x1b[2J" if w < blocks.UNWRAPPED else "\n") + "\n".join(lines), flush=True)
    was_fix = fix_before or ((last := fix.last(m)) is not None and records.seconds(last.get("t")) >= int(began))
    if outcome[0] in index.DONE:  # finished, or no more progress (finished by hand)
        offer_then_forget(m, record)
    drop_dead_streams()  # nor can it make the exit code 120
    if outcome[0] in ("done", "no-progress") and not was_fix and view is None and terminal.is_interactive():
        # the migration just finished with features still open: work on them now?
        with contextlib.suppress(terminal.NotATerminal):
            signal.signal(signal.SIGINT, signal.default_int_handler)
            if choice := _work_question(m, fix.anything(features.load(m.data)), ended=True):
                return _continue(index.find(str(m.folder))[0], choice)
    return EXIT.get(outcome[0], 0)


@contextlib.contextmanager
def _kept_awake(state: State) -> Iterator[None]:
    """Sleep held off while the screen is up (setting keep_awake); a lock that can't be had is a notice, never a stop."""
    if config.get("keep_awake")[0] != "on":
        yield
        return
    with power.awake(AWAKE_WHY) as why:
        if why is None:
            state.awake = True
        else:
            state.notices.append(t("screen.no_keep_awake", why=why))
        yield


def _ring_at_end(state: State, outcome: tuple[str, str]) -> None:
    """The end screen's bell and notification: finished, no more progress, or stopped and why; none when the user
    stopped it (Ctrl+C twice: they are there). Waits briefly for a notification still being shown (Windows)."""
    reason, text = outcome
    name = state.m.name
    if reason == "stopped":
        return
    if reason in index.DONE:  # a failed final build follows a stop in progress
        key = {"done": "notify.finished", "final-build-failed": "notify.build_failed"}.get(reason, "notify.no_progress")
        attention.attention(state, "end", key, name=name)
    else:
        attention.attention(state, "end", "notify.stopped", name=name, why=_why_stopped(state, reason, text))
    notify.wait()


def _why_stopped(state: State, reason: str, text: str) -> str:
    """The stop's status text for the end notification (status says the same); the bare reason if it can't be made:
    the notification never costs the end screen."""
    key = f"status.why.{reason}"
    params: dict[str, object] = {"n": records.last_round(state.m), "text": agent_loop.ending_text(reason, _safe(text)) or "?",
                                 **migrations.disk_params(state.disk)}
    try:
        if reason in migrations.NEEDS_YOU:  # the migration's AI names its tool, provider and login command
            params = ending_params(state.m, reason, str(params["text"])) | params
        return t(key, **params) if messages.has(key) else reason
    except (Exception, config.ConfigError):
        return reason


def build_mask(m: Migration, record: dict[str, object], signer: signing.Signer | None, accounts: list[Account]
               ) -> masking.Mask:
    """Every secret this migrate knows: the signing passwords (once the signing load has them), every login variable
    in harmonify's environment, passed to the AI tool or not (origin "ai": agent code can read the customer's shell
    files and print one), the test accounts and the project's secret values, found again now (records hold none),
    from original/ or, once that is gone, source/."""
    mask = agent_loop.signing_mask(signer)
    for name, provider in ai_backend.LOGIN_VARS.items():
        if value := os.environ.get(name):
            mask.add("secret.what.api_key", value, "ai", provider=provider)
    for a in accounts:
        mask.pair(a.user, a.password, "secret.what.account", "store")
    if (login := network.secrets()) is not None:  # the proxy's, as Claude Code's environment holds it
        mask.pair(*login, "secret.what.proxy", "proxy")
    answers = record.get("answers")
    allow = isinstance(answers, dict) and answers.get("service_configs") == "allowed"
    root = m.original if m.original.is_dir() else m.work / "source"
    for k in withhold.values(root, allow_service=allow):
        mask.add(k.what, k.value, k.origin, **k.params)
    return mask


def layout_built(m: Migration) -> bool:
    """The record as it is now says harmonify built the original app (its build ran after `record` was read)."""
    try:
        return layout.open(m.folder)[1].get("source_apk_built") is True
    except config.ConfigError:
        return False


def offer_then_forget(m: Migration, record: dict[str, object]) -> None:
    """A done migration's clear-data offer, which Ctrl+C may end (the run is over), then at_done with signals ignored
    again: a second Ctrl+C can't leave the test account in the password store."""
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        clear_offer.ask(m)
    finally:
        agent_loop._quiet()
        at_done(m, record)


def at_done(m: Migration, record: dict[str, object]) -> None:
    """What a finished migration no longer keeps: its password-store entries and an original APK harmonify built; the
    finish deleted the copies of the project (original/, build-copy/, android-build/). A store that can't be reached
    keeps the entries until `harmonify remove` deletes them."""
    with contextlib.suppress(secret_store.SecretStoreError):
        if isinstance(mid := record.get("id"), str) and mid:
            secrets.forget(mid)
    if layout_built(m):  # harmonify built it: deleted at done
        with contextlib.suppress(OSError):
            files.unlink_beneath(m.data, f"records/{agent_loop.ORIGINAL_APK}")  # never through a link
        with contextlib.suppress(OSError):
            files.remove_tree(m.data, f"records/{build.ORIGINAL_APP}")  # an iOS app's: a folder


def _name(m: Migration) -> str:
    """The migration as `harmonify migrate` takes it, quoted for the shell."""
    return migrations.continue_command(m.folder).removeprefix("harmonify migrate ")


Under = list[tuple[str, terminal.Colour | None]]  # lines under the end screen's result line, each in its colour


def end_screen(state: State, outcome: tuple[str, str], devices: phones.Phones | None = None,
               width: int | None = None, this_time: str = "") -> list[str]:
    """What stays in the window after the screen closes, in a fixed order: the bold title with the grey time on the
    right; the bold result line under its mark, with the AI tool's own words on a grey line
    of their own and the feature counts under it (final ones when the migration can't be continued); what needs the
    user as `!` lines (what a pause the user stopped in still waits for, the space to free up, the AI's Needs you
    list, the features behind a login, the secret values found, the test account, the phone settings not set back);
    one bold next step; the grey paths as ~/... (Report bold once finished); the don't-share line last. The run's
    notices were on the live screen and aren't said again. `devices`: the run's phones (their set-back lines).
    `this_time`: the interactive fix mode's line of what this sitting did, under the counts."""
    w = width or blocks.columns()
    inner = w - 1  # every row but the title's starts one column in
    m, (reason, text) = state.m, outcome
    runs = records.with_unended(m, records.read(m))  # a round harmonify was closed during: to its last activity seen
    name, final = _name(m), reason in index.DONE
    go_on, install, chat = migrations.continue_command(m.folder), f"harmonify install {name}", _chat_command(m)
    keep = [go_on, install, chat]
    words = agent_loop.ending_text(reason, _safe(text)) or "?"  # the AI tool's own (or an error's), as run-end keeps them
    params = ending_params(m, reason, words) if reason in ACCOUNT_ENDS or reason == "crash-loop" else {}

    title = _safe(t("screen.title", app=state.app))
    if final:
        active = records.run_time(records.without_follow_up(runs)).active
        elapsed = None if active is None else messages.rounded_duration(active)
    else:
        elapsed = migrations.duration(time.monotonic() - state.opened)
    clock_key = "end.finished_in" if reason in ("done", "final-build-failed") else "end.stopped_after"
    clock = t("end.time_not_recorded") if elapsed is None else t(clock_key, time=elapsed)
    if this_time:  # a sitting of the interactive mode: its own time, never the migration's
        clock = t("issues.end.clock", time=migrations.duration(time.monotonic() - state.opened))
    gap = w - terminal._width(title) - terminal._width(clock)
    head = [terminal.paint(title, "bold") + " " * (2 if w >= blocks.UNWRAPPED else gap) + terminal.paint(clock, "grey")]
    if gap < 2:  # a narrow window: the time under the title
        head = [*(terminal.paint(row, "bold") for row in terminal.wrap(title, w)), terminal.paint(clock, "grey")]

    said: Under = []  # under the result line: before the counts, then after them
    after: Under = [] if final or reason == "stopped" else [(t("end.saved"), None)]
    end = next((r for r in reversed(runs) if r.get("type") == "run-end"), {})
    notes: list[list[str]] = []  # the `!` lines
    if reason == "done":
        mark = "✓"
        serial = _installed(runs)
        result = t("end.result.done", app=_safe(state.app), serial=serial) if serial else \
            t("end.result.migrated", app=_safe(state.app))
    elif reason == "final-build-failed":
        mark, result = "✗", t("end.result.build_failed")
        after = [(t("end.build_failed.kept"), "grey")]
    elif reason == "no-progress":
        mark, result = "!", t("end.result.no_progress")
    elif reason == "stopped":
        mark, result = "‖", t("issues.end.stopped" if this_time else "end.result.stopped")
        if this_time and text:  # why the sitting couldn't finish (a cut-off step's change that couldn't be taken back)
            said = [(words, None)]
        if (p := state.stopped_in) is not None:  # a pause the stop cut short: still open
            notes.append(_still(p, inner))
    elif reason == "finish-failed":  # the key, path and reason run-end keeps; its text names the command
        mark, result = "✗", t("end.head.not_finished", app=_safe(state.app))
        said = [(_safe(migrations.finish_failed({"text": text, **end}, name, m.folder)), None)]
        after = []
    elif reason == "codex-check":  # harmonify's own text, its guidance last
        mark, result = "✗", t("end.result.codex_check")
        said = [(words, None)]
    elif reason in (*ACCOUNT_ENDS, "error", "crash-loop", "disk-full"):
        mark = "✗"
        why = t(_own(m, f"end.why.{reason}"), **params, **migrations.disk_params(end))
        result = t("end.result.by_harmonify", reason=why)
        if reason == "error":
            said = [(words, "grey")]
        elif reason != "disk-full" and reason != "codex-config":  # codex-config's reason names the refused setting
            said = [(t("end.tool_said", tool=params["tool"], text=words), "grey")]
        if reason == "disk-full":  # what to free up first
            free = end["free"] if isinstance(end.get("free"), int) else 0
            how, *ways = (_safe(x) for x in _free_up(Path(str(end.get("path", m.folder.parent))), free, m))
            ways = [*(x.removeprefix("  · ") for x in ways), *([t("end.disk_explorer")] if sys.platform == "win32" else [])]
            notes.append(_noted(how, inner) + _bullets(ways, inner, keep))
    else:  # interrupted, or an old run's end reason: its status text
        key = f"status.why.{reason}"
        mark = "‖"
        result = t(key, n=records.last_round(m), text=_safe(text)[:300] or "?") if messages.has(key) else reason

    counts = so_far(m)
    label = t("counts.label")
    line = blocks.counts_line(counts, final=final, width=w, own=t("counts.own_list") if reason == "no-progress" else "",
                              lead="     " + label + " " * (not label.endswith("："))) if counts else ""
    rows = [" " + row for row in blocks.status(mark, result, "", inner)]
    rows += _rows_under(said, w, keep) + (line.split("\n") if line else []) + _rows_under(after, w, keep)
    rows += _rows_under([(this_time, None), *([(t("issues.end.again", command=chat), "grey")] if reason == "done" else [])]
                        if this_time else [], w, keep)

    items, gated = needs_you_lines(m)
    if items:
        needs, note = t("end.needs_you"), t("end.needs_you.note")
        notes.append(blocks.painted(_noted(needs + " " * (not note.startswith("（")) + note, inner),
                                    [(needs, "bold"), (note, "grey")])
                     + _bullets(items, inner))
    notes += [_noted(gated, inner)] if gated else []
    if n := sum(n for _, n, *_ in needs_you.waiting(m).get("agc", [])):
        notes.append(_noted(t("end.agc_one" if n == 1 else "end.agc", n=n, names=_waiting_names(m)), inner))
    if final:  # finished, or no more progress: at_done forgets the account after this screen
        for found in secret_lines(m):
            first, *more = found.split("\n")
            notes.append(_noted(first, inner) + _bullets(more, inner))
        if kept := in_place.kept(m):
            notes.append(_noted(_safe(t("end.kept_changes", project=finish.target(m).name, folder=kept)), inner))
        if kept := own_project.kept_signing(m):
            notes.append(_noted(_safe(t("end.kept_signing", project=finish.target(m).name, file=kept)), inner))
        if in_place.own(m) and reason != "final-build-failed":  # "built and checked": only a build that passed
            notes.append(_noted(_safe(t("end.own_changes", project=finish.target(m).name, command=install)), inner,
                                keep))
        withheld = _withheld_count(m)
        notes += [_noted(x, inner) for x in [*_account_lines(m), *([t("end.withheld", n=withheld)] if withheld else [])]]
        if icons := _apple_icons(m):  # SF Symbols drawn into the project: the customer decides before publishing
            notes.append(_noted(t("end.sf_symbols.macos", n=icons), inner))
    fine = t("end.screens_restored")
    notes += [_noted(_safe(x), inner) for x in (devices.said_back if devices is not None else []) if x != fine]

    steps: list[str] = []
    if reason == "final-build-failed":
        steps = _step(t("end.to_fix"), t("end.fix_build.windows" if sys.platform == "win32" else "end.fix_build.linux",
                                         command=install), inner, keep)
    elif reason == "no-progress":  # finish by hand, or a new migration with the next effort up
        again, commands = _higher_effort(m)
        steps = [" " + terminal.paint(row, "bold") for row in terminal.wrap(t("end.what_you_can_do"), inner)] + \
            _bullets([t("end.by_hand", command=install), *again], inner, [install, *commands])
    elif before := t(_own(m, f"end.before.{reason}"), **params) if reason in ACCOUNT_ENDS and reason != "codex-check" else \
            t("end.before.crash-loop", command=fix) if reason == "crash-loop" and (
                fix := ai_backend.of(index._record(m.folder) or {}).fix(text)) else "":
        steps = _step(t("end.next.before"), before, inner, [*keep, str(params.get("command") or "")]) + \
            _step(t("end.next.then"), go_on, inner, keep)
    elif reason not in ("done", "finish-failed"):
        said_go_on = t("status.to_continue", command=go_on)
        steps = _step(said_go_on[:said_go_on.index(go_on)].rstrip(), go_on, inner, keep)

    serial = _installed(runs) if reason != "done" else ""  # done's result line says where it is installed
    pairs = [(t("status.label.report"), _safe(terminal.short_path(m.report)) if m.report.is_file() else ""),
             (t("end.label.project"), _safe(terminal.short_path(finish.project_dir(m))) if final else ""),
             (t("end.label.phone"), t("end.installed_on", serial=serial) if serial else ""),
             (t("status.label.log"), _safe(terminal.short_path(m.logs)))]
    pad = max(terminal._width(k) for k, _ in pairs) + 2  # the same column on every end screen
    pairs = [(k, v) for k, v in pairs if v]
    paths = []
    for k, v in pairs:
        hung = blocks._hang(" " + k + " " * (pad - terminal._width(k)), v, w)
        bold = final and k == t("status.label.report")  # a finished one's Report: bold, the rest grey
        paths += [" " + terminal.paint(k, "bold") + hung[0][1 + len(k):], *hung[1:]] if bold else \
            [terminal.paint(row, "grey") for row in hung]
    change = []
    if reason == "done":  # how to change it: grey, its command plain
        change = [row for step in next_steps(m) for part in step.split("\n")
                  for row in _grey_but(terminal.wrap(blocks._breaks(part, keep), inner, "", keep), keep)]
    share = [terminal.paint(row, "grey") for row in blocks.wrapped(" " + t("status.no_share"), w)]
    return blocks.screen(head, rows, [row for note in notes for row in note], steps, paths, change, share)


def _apple_icons(m: Migration) -> int:
    """How many SF Symbols harmonify drew into the finished project as pictures; 0 for none, or a migration this
    can't read."""
    from harmonify.agent.hmfy import resources

    record = index._record(m.folder) or {}
    if record.get("source_platform") != "ios" or "resources" not in record:
        return 0
    try:
        return len(resources.apple_icons(finish.project_dir(m), resources.scope(m.work / "source", record),
                                         resources.closed_lines(features.load(m.data))))
    except (OSError, SystemExit, ValueError):
        return 0


def _noted(text: str, width: int, keep: Sequence[str] = ()) -> list[str]:
    """A `!` line one column in, its rows and its own further lines under its text."""
    return [" " + row for row in blocks.marked("!", text, width, keep)]


def _bullets(items: Sequence[str], width: int, keep: Sequence[str] = ()) -> list[str]:
    """`·` lines under a `!` line, each item's own further lines (a command) under its text."""
    return [" " + row for item in items for row in blocks._hang(blocks.BULLET, item, width, keep)]


def _step(label: str, text: str, width: int, keep: Sequence[str]) -> list[str]:
    """The bold `label` and its `text` one column in, the text's further lines (a command) under the label, 2 columns
    in."""
    first, *more = text.split("\n")
    rows = terminal.wrap(label + " " * (not label.endswith("：")) + first, width, "  ", keep)
    rows = [rows[0][2:], *rows[1:], *(row for part in more for row in terminal.wrap(part, width, "  ", keep))]
    if rows[0].startswith(label):
        rows[0] = terminal.paint(label, "bold") + rows[0][len(label):]
    return [" " + row for row in rows]


def _grey_but(rows: list[str], keep: Sequence[str]) -> list[str]:
    """`rows` one column in and grey, but for the first command of `keep` each holds."""
    out = []
    for row in rows:
        k = next((k for k in keep if k in row), "")
        i = row.index(k) if k else len(row)
        out.append(" " + terminal.paint(row[:i], "grey") + k + (terminal.paint(row[i + len(k):], "grey")
                                                               if row[i + len(k):] else ""))
    return out


def _rows_under(lines: Under, width: int, keep: Sequence[str]) -> list[str]:
    """Lines under the result line, 5 columns in, each in its colour (None: plain)."""
    return [terminal.paint(row, colour) if colour else row for text, colour in lines
            for row in blocks._hang("     ", text, width, keep)]


def _still(p: Paused, width: int) -> list[str]:
    """What a pause the user stopped in still waits for: a disconnected phone and what to do before continuing, or the
    pause's own words."""
    params = p.params if isinstance(p.params, dict) else {}
    if p.cause in ("phone-missing", "android-missing") and not params.get("state"):
        kind = "android" if p.cause == "android-missing" else "harmonyos"
        return _noted(_safe(t("end.paused.phone_missing", kind=t(f"device.kind.{kind}"),
                              serial=str(params.get("serial", "?")))) + "\n" + t("end.paused.reconnect"), width)
    cause = pause.cause_text(p.cause, params)
    return _noted(_safe(t("end.paused.other", cause=cause.rstrip(".。"))), width)


def needs_you_lines(m: Migration) -> tuple[list[str], str]:
    """The "Needs you" block's items, the AI's list from JOURNAL.md (and "and N more"), and the line for the features
    behind a login it couldn't check when no test account was given ("" when there are none)."""
    items, more = needs_you.from_journal(m.work)
    gated = 0 if given_account(m) else needs_you.login_gated(m)
    return ([*(_safe(item) for item in items),
             *([_safe(t("end.needs_more", n=more, path=m.work / "JOURNAL.md"))] if more else [])],
            t("end.login_gated_one" if gated == 1 else "end.login_gated", n=gated) if gated else "")


def next_steps(m: Migration) -> list[str]:
    """How to change and reinstall a finished project, one item each: any editor and `harmonify install` on Linux;
    where DevEco Studio runs (Windows and macOS), that the project has the signing files when harmonify put them
    there, else DevEco Studio with the signing files the user gave (when they are all still there: the
    signing setup recorded where each came from, each on its own line), else with harmonify's copies."""
    name = _name(m)
    if sys.platform == "linux":
        return [t("end.change", command=f"harmonify install {name}")]
    if project_signing.written(m):
        return [t("end.next_signed"), t("end.next_windows_install", name=name)]
    given = (signing.state() or {}).get("from")
    paths = [given.get(k) for k in ("cert", "keystore", "profile")] if isinstance(given, dict) else []
    if paths and all(isinstance(p, str) and p and os.path.isfile(p) for p in paths):
        return ["\n".join([t("end.next_windows_own"), *paths]),  # type: ignore[list-item]
                t("end.next_windows_install", name=name)]
    return [t("end.next_windows"), t("end.next_windows_copies", signing=signing.signing_dir()),
            t("end.next_windows_install", name=name)]


def build_failed_next(m: Migration) -> str:
    """How to fix a project whose final build failed, and install it."""
    key = "end.build_failed.next_windows" if sys.platform == "win32" else "end.build_failed.next_linux"
    return t(key, project=terminal.short_path(finish.project_dir(m)), name=_name(m))


def _higher_effort(m: Migration) -> tuple[list[str], list[str]]:
    """The no-progress line offering a new migration at the next effort above the recorded one, and its two commands
    (each kept whole when wrapped); none at the top. The project as ~/... where the shell takes it so."""
    record = index._record(m.folder) or {}
    b = ai_backend.of(record)
    if (effort := b.newer_effort(agent_loop.run_settings(m)[1])) is None:
        return [], []
    project = record.get("project")
    quoted = host.shell_quote(project) if isinstance(project, str) and project else "<project folder>"
    if quoted == project and os.name != "nt":  # no quotes needed: ~/ expands
        quoted = terminal.short_path(quoted)
    key, quoted = f"{b.name}_effort", _safe(quoted)
    return ([t("end.no_progress.effort", key=key, effort=effort, project=quoted)],
            [f"harmonify config {key} {effort}", f"harmonify migrate {quoted}"])


ACCOUNT_ENDS = ("logged-out", "plan-limit", "key-refused", "credit", "model-unavailable", "codex-check", "codex-config")


def _own(m: Migration, key: str) -> str:
    """`key`, or its wording for a migration on the customer's own AI service where there is one (`key`.custom)."""
    own = f"{key}.custom"
    return own if messages.has(own) and ai_backend.of(ai_backend.record(m)).name == "custom" else key


def ending_params(m: Migration, reason: str, text: str) -> dict[str, object]:
    """What an account ending's text names, from the migration's AI: its tool, provider and plan, the tool's own login
    command, the model setting, the model it ran with and the continue command; a Codex ending its version and
    the failed checks or the refused setting (`text`). status says the same."""
    from harmonify.cli.uninstall import ACCOUNTS  # here, as in consent: uninstall's modules load only when needed

    b = ai_backend.of(ai_backend.record(m))
    codex = {"version": b.version() or "?", "cases": text, "field": text} \
        if reason.startswith("codex-") else {}
    return codex | {"tool": b.tool, "provider": b.provider, "text": text, "model": agent_loop.run_settings(m)[0],
            "command": b.customer_login_text(), "name": _name(m), "key": f"{b.name}_model",
            "account": ACCOUNTS.get(b.name, b.provider)}


def _withheld_count(m: Migration) -> int:
    try:
        w = config._load(m.record_file).get("withheld")
    except config.ConfigError:
        return 0
    return int(w.get("count") or 0) if isinstance(w, dict) and isinstance(w.get("count"), int) else 0


def given_account(m: Migration) -> bool:
    """Whether the user gave this migration a test account (its record's answer; never the value)."""
    try:
        answers = config._load(m.record_file).get("answers")
    except config.ConfigError:
        return False
    return isinstance(answers, dict) and answers.get("test_account") == "given"


SECRETS_SHOWN = 5  # the end screen's findings; the report lists every one


def secret_lines(m: Migration) -> list[str]:
    """The end screen's keys block items from the finish's secret scan of the delivered project or JOURNAL.md (its
    full path: it isn't in the project): what it found, source files first, under one line; the build folders that
    hold more; what to do; what it couldn't read. None when it found nothing and read everything, or didn't run."""
    s = finish.scanned(m)
    if s is None:
        return []
    lines = []
    in_project = any(not journal for *_, journal in s.found)
    if s.found:
        lines.append("\n".join([t("end.secrets_found", n=len(s.found)),
                                *(_safe(t("end.secret_line", file=file, line=line, what=what))
                                  for file, line, what, _ in s.found[:SECRETS_SHOWN]),
                                *([t("end.secrets_more", n=len(s.found) - SECRETS_SHOWN)]
                                  if len(s.found) > SECRETS_SHOWN else [])]))
    if s.generated:  # "fixing the code fixes these" only when the code holds them too
        folders = _safe(", ".join(s.build_folders[:SECRETS_SHOWN]) + (", ..." if len(s.build_folders) > SECRETS_SHOWN
                                                                     else ""))
        lines.append(t("end.secrets_build" if in_project else "end.secrets_build_only", folders=folders))
    if in_project:
        lines.append(t("end.secrets_fix"))
    if any(journal for *_, journal in s.found):
        lines.append(t("end.secrets_journal_fix"))
    if s.unread:
        lines.append(_safe(t("end.secrets_unread", n=s.unread, path=s.unread_first)))
    return lines


def _account_lines(m: Migration) -> list[str]:
    """A finished migration's test account advice: where it may still be logged in, or that it was never typed; for
    several accounts, about all of them."""
    if not given_account(m):
        return []
    many = "_many" if len(secrets.test_accounts(config._load(m.record_file))) > 1 else ""
    if places := secrets.where_typed(m):
        return [_safe(t("end.account_typed" + many, where=secrets.where_text(places)))]
    if secrets.where_typed(m, deleted=True):  # deleted since, but the AI may have seen it
        return [t(("end.account_typed_iphone" if secrets.typed_on_iphone(m) else "end.account_typed_simulator") + many)]
    return [t("end.account_unused" + many)]


def _installed(runs: list[dict]) -> str:
    """The HarmonyOS phone harmonify's final install went to, once the phone confirmed it; else ""."""
    install = next((r for r in reversed(runs) if r.get("type") == "final-install"), {})
    return str(install.get("serial") or "") if install.get("ok") is True else ""
