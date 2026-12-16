"""Setup steps 1 (language and the password store), 12 (where migrations go), 13 (during a run) and 14 (summary)."""

from __future__ import annotations

import os
import subprocess
import contextlib
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from harmonify import config, messages, terminal, toolchain
from harmonify.messages import t
from harmonify.setup import Ctx, Outcome, Step
from harmonify.system import admin, host, notify, secret_store

if TYPE_CHECKING:
    from harmonify import doctor

LONGPATHS = r"HKLM\SYSTEM\CurrentControlSet\Control\FileSystem"
SWITCHES = (("notifications", "setup.notify_ask"), ("keep_awake", "setup.awake_ask"),
            ("auto_download", "setup.download_ask"))
RECOMMENDED = {k: config.SETTINGS[k].find()[0] for k in ("question_timeout", *(k for k, _ in SWITCHES))
               if k in config.SETTINGS}  # step 13's recommended settings (the defaults)


def _error(e: config.ConfigError) -> str:
    return terminal.error_text(e, short=True)


def _word(key: str) -> str:
    from harmonify.cli import config as config_cli

    return config_cli._shown(key)[0]


def readable() -> bool:
    """False only when the computer's language is one that is neither English nor Chinese (the welcome comes after
    the language question then); an unset or C/POSIX locale is readable."""
    lang = host.ui_locale().split(".")[0].split("@")[0].replace("-", "_").split("_")[0].lower()
    return lang in ("", "c", "posix", "en", "zh")


def welcome() -> bool:
    """What a migration needs, shown on a first setup; False on Esc (setup stops)."""
    from harmonify import setup

    title = t("setup.welcome.title")
    with terminal.framed(title, t("setup.esc.stop"), steps=setup.shown(None, title)):
        mac = sys.platform == "darwin"  # iOS apps too
        phones = ("phones.macos", "devices.macos") if mac else ("phones",)
        why = [t("setup.welcome.what.macos" if mac else "setup.welcome.what"), t("setup.welcome.need"),
               *(f"  · {t(f'setup.welcome.{k}')}" for k in (*phones, "huawei", "ai"))]
        return terminal.menu("", [t("setup.welcome.start")], default=0, why=why) is not None


def language(ctx: Ctx) -> Outcome:
    """The language, then the password store: without one setup can't go on (no plain-text fallback)."""
    from harmonify import setup

    first = not setup.markers()
    if first and readable() and not welcome():
        return "stop"
    current: str | None = config.get("language")[0]
    default = config.LANGUAGES.index(current) if ctx.again else int(messages.detected() == "zh")
    i = terminal.menu(t("setup.language_ask"), [t(f"config.value.{lang}") for lang in config.LANGUAGES], default=default)
    if i is not None:
        config.set_value("language", config.LANGUAGES[i])
        if first and not readable() and not welcome():
            return "stop"
    if secret_store.available() is not None:  # also after Esc: nothing later works without a store
        terminal.note(t("setup.store_missing") + "\n" + t("setup.store_fix.macos" if sys.platform == "darwin" else "setup.store_fix"), err=True)
        return "stop"
    return "done" if i is not None else "skipped"


def _long_paths(value: str) -> list[str]:
    return [host.system32("reg.exe"), "add", LONGPATHS, "/v", "LongPathsEnabled", "/t", "REG_DWORD", "/d", value, "/f"]


def _offer_long_paths() -> bool:
    """Windows' long-path setting, through the admin prompt; refused or no: the step goes on. False on Esc."""
    if sys.platform != "win32" or host.long_paths():
        return True
    choice = terminal.menu(t("setup.longpaths_ask"), [t("term.recommended", option=t("term.yes")), t("term.no")])
    if choice is None:
        return False
    if choice == 0:  # recorded first: a kill during the prompt's wait still leaves the record for uninstall
        config.record_change("long_paths", subprocess.list2cmdline(_long_paths("0")))
        state = admin.run_admin(_long_paths("1"), t("setup.longpaths_ask")).state
        if state == "refused" or (state == "unavailable" and not host.long_paths()):  # nothing ran
            config.remove_change("long_paths")
    return True


def own_folder(p: Path) -> Path | None:
    """harmonify's settings, tool or program folder when `p` is one of them or inside one: uninstall would
    delete the migrations with it."""
    real = Path(os.path.realpath(p))
    for folder in (config.config_path(), toolchain.tools_path(), config.program_dir()):
        top = Path(os.path.realpath(folder))
        if real == top or top in real.parents:
            return folder
    return None


def _unsafe_home() -> bool:
    """A home folder with characters hvigor refuses: the default under it can't work (Linux; Windows keeps everything in
    config.windows_root())."""
    return any(not config.BUILD_PATH_CHAR.fullmatch(c) for part in Path.home().parts[1:] for c in part)


def save_migrations(raw: str) -> Path | None:
    """Checks, creates (private) and saves the migrations folder; None after noting why it can't be used."""
    try:
        p = Path(config._path(raw, "migrations_dir"))
        if (own := own_folder(p)) is not None:
            terminal.note(t("setup.migrations_inside", path=terminal.short_path(p), folder=terminal.short_path(own)),
                          err=True)
            return None
        config._check_migrations(raw)  # characters hvigor refuses, the AI tool's limits, not a file
        config.private_dir(p)
        config.set_value("migrations_dir", str(p))
    except config.ConfigError as e:
        terminal.note(_error(e), err=True)
        return None
    return p


def migrations(ctx: Ctx) -> Outcome:
    if not _offer_long_paths():
        return "skipped"
    if config.windows_root() is not None:  # always <root>\Projects, said with the root at step 2: no question
        try:
            p = config.private_dir(config.migrations_path(), own=True)
        except config.ConfigError as e:
            terminal.note(_error(e), err=True)
            return "skipped"
        return _found(p)
    unsafe = _unsafe_home()
    default = str(config.migrations_path()) if config.value("migrations_dir") or not unsafe else ""
    if unsafe and not default:
        terminal.note(t("setup.unsafe_home_linux", home=terminal.short_path(Path.home())))
    while True:
        raw = terminal.text(t("setup.migrations_ask"), default=default, esc_cancels=True)
        if raw is None:
            return "skipped"
        # the offered folder as offered (Enter); only a typed or dropped answer is decoded once
        if raw.strip() and (p := save_migrations(raw if raw == default else terminal.answer_path(raw))) is not None:
            break
    return _found(p)


def _found(p: Path) -> Outcome:
    from harmonify.migration import index

    found = [e.name for e in index.entries() if os.path.dirname(e.folder) == os.path.realpath(p)]
    if found:
        terminal.note(t("setup.migrations_found", n=len(found), folder=terminal.short_path(p), names=", ".join(found)))
    return "done"


def _notification_seen() -> bool | None:
    """A test notification, then whether it showed; no: how to allow them (the setting stays on: the bell works)."""
    terminal.bell(notify.sequence("harmonify", t("setup.notify_test")))  # macOS: the terminal shows it
    notify.send("harmonify", t("setup.notify_test"))
    notify.wait(notify.TOAST_SECONDS)  # Windows shows it from a thread
    seen = terminal.confirm(t("setup.notify_seen"), default=True)
    if seen is False:
        terminal.note(t("setup.notify_fix.macos", terminal=notify.terminal_app()) if sys.platform == "darwin" else
                      t("setup.notify_fix.windows" if sys.platform == "win32" else "setup.notify_fix.linux"))
    return seen


def _per_setting() -> Outcome:
    """Each setting on its own screen, its current value the default."""
    while True:
        raw = terminal.text(t("setup.timeout_ask"), default=config.get("question_timeout")[0], esc_cancels=True)
        if raw is None:
            return "skipped"
        try:
            config.set_value("question_timeout", raw)
            break
        except config.ConfigError as e:
            terminal.note(_error(e), err=True)
    for key, ask in SWITCHES:
        if key not in config.SETTINGS:  # a setting this version doesn't have
            continue
        options, why = [t("term.yes"), t("term.no")], []
        if key == "notifications" and sys.platform == "darwin" and notify.terminal_app() is None:  # the bell only
            why = [t("setup.notify_bell.apple_terminal.macos" if os.environ.get("TERM_PROGRAM") == "Apple_Terminal"
                     else "setup.notify_bell.macos")]
        elif key == "notifications":
            options.append(t("setup.notify_test_item"))
        choice = terminal.menu(t(ask), options, default=0 if config.get(key)[0] == "on" else 1, why=why)
        if choice is None:
            return "skipped"
        config.set_value(key, "off" if choice == 1 else "on")
        if choice == 2 and _notification_seen() is None:
            return "skipped"
    return "done"


def during_run(ctx: Ctx) -> Outcome:
    if any(config.get(k)[0] != v for k, v in RECOMMENDED.items()):
        return _per_setting()
    points = {"question_timeout": t("setup.during.timeout", minutes=RECOMMENDED.get("question_timeout")),
              "notifications": t("setup.during.notify"), "keep_awake": t("setup.during.awake"),
              "auto_download": t("setup.during.download")}
    choice = terminal.menu("", [t("setup.during.use"), t("setup.during.change")],
                           why=[t("setup.during.head"), *("  \u00b7 " + points[k] for k in RECOMMENDED)])
    if choice is None:
        return "skipped"
    return _per_setting() if choice == 1 else "done"


def _knows_command() -> bool:
    """Whether this window finds this harmonify by name (a window opened before the install doesn't)."""
    found = host.which("harmonify")
    same = host.fold(os.path.realpath(found or "")) == host.fold(os.path.realpath(sys.argv[0]))
    return found is not None and same


NEEDS: dict[str, tuple[str, int | None]] = {  # doctor check -> (setup.needs.<slug>, the step whose continue line fixes it)
    "operating system": ("os", None), "elevated": ("elevated", None), "sandbox": ("sandbox", None), "setup": ("setup", 1),
    "systemd": ("systemd", None), "process control": ("process_control_macos" if sys.platform == "darwin" else "process_control", None), "folders": ("folders", None),
    "disk": ("folders", None), "migrations folder": ("migrations", 12), "Git for Windows": ("git", 2),
    "HarmonyOS tools": ("tools", 7), "Java": ("java", 8), "password store": ("password_store", None),
    "signing": ("signing", 11), "signing match": ("signing", 11), "signing expiry": ("signing_expiry", None),
    "servers": ("servers", None), "proxy": ("proxy", 3), "AI tool": ("ai_tool", 4),
    "HarmonyOS phone": ("harmony_phone", None), "Android phone": ("android_phone", None),
    "AI service": ("ai_service", None), "AI consent": ("consent", 5), "download servers": ("download_servers", None),
    "virtualisation": ("virtualisation", 9), "sandbox self-test": ("sandbox", None),
    # doctor's own line and fix, not a continue line: the Xcode step is optional, and once it is left for later that
    # line names the re-run from step 1
    "Xcode": ("xcode", None), "iOS Simulator": ("simulator", None), "iPhone": ("iphone", None),
}
# said with doctor's line: Xcode missing, never opened, too old, no Simulator, the iPhone away or its Developer Mode
# off each differ; the sandbox's fix is its own
DOCTORS_OWN = ("xcode", "simulator", "iphone", "sandbox")


def _items(results: list[tuple[doctor.Check, list[doctor.Line]]]) -> list[tuple[str, int | None, str, str, bool]]:
    """(slug, step, problem, fix, whether the fix is a step's continue line) per failing check, each slug once."""
    from harmonify import setup
    from harmonify.ai import backend

    start = next((n for n in setup.unfinished(True) if n != 14), 1)  # the summary itself is never the step to continue at
    items: list[tuple[str, int | None, str, str, bool]] = []
    seen: set[str] = set()
    for c, lines in results:
        fails = [line for line in lines if line.mark == "fail"]
        if c.name not in NEEDS or not fails:
            continue
        slug, step = NEEDS[c.name]
        b = backend.get(config.get("ai")[0])
        fix = ""
        if c.name == "AI tool" and b.program() is not None and b.version() is not None:
            if any(line.text == t("ai.logged_out", tool=b.tool) for line in fails):
                slug, step = "sign_in", None
                fix = b.customer_login_text()
            else:  # too old (its update command), or anything else: harmonify doctor tells more
                slug, step = "ai_tool_problem", None
                old = t("ai.old.fix", command=b.update_command())
                fix = old if any(line.fix == old for line in fails) else t("setup.needs.ai_tool_problem.fix")
        if slug in seen:
            continue
        seen.add(slug)
        if slug in DOCTORS_OWN:  # a line without a fix is a check that crashed (doctor._safe)
            problem, fix = fails[0].text, fails[0].fix or t("doctor.crashed.fix")
        else:
            problem = t(f"setup.needs.{slug}", tool=b.tool)
        if step is not None:
            fix = t("setup.needs.step_fix", n=setup.position(start))
        elif not fix:
            fix = t(f"setup.needs.{slug}.fix")
        items.append((slug, step, problem, fix, step is not None))
    if any(i[4] for i in items if i[0] != "setup"):  # "setup" says nothing a step fix doesn't
        items = [i for i in items if i[0] != "setup"]
    return items


def needs(results: list[tuple[doctor.Check, list[doctor.Line]]]) -> list[tuple[str, str]]:
    """(problem, fix) for each failing check, each problem once, in registry order. Warnings never show."""
    return [(problem, fix) for _, _, problem, fix, _ in _items(results)]


def summary(ctx: Ctx) -> Outcome:
    from harmonify import doctor, setup

    routed = ctx.from_command is not None
    marks = setup.markers()
    terminal.page([t("setup.summary.checking")], keep_notes=True)  # the final page shows the earlier steps' notes
    items = _items(doctor.run())
    failing = {i[1] for i in items if i[0] != "setup"}  # a done step whose check fails is not Ready ("setup": none)
    answers = [a for s in setup.steps()
               if s.n != 14 and s.n not in failing and setup._done(s, marks, False) and (a := s.answer())]
    folder = config.windows_root()
    files = t("setup.summary.files.windows", folder=folder) if folder is not None else \
        t("setup.summary.files", folder=terminal.short_path(config.config_path()))
    problems = [(i[2], i[3]) for i in items]
    column = max((terminal._width(p) for p, _ in problems), default=0) + 2
    end = [""]
    if not routed and not _knows_command():
        end += [t("setup.new_window.windows" if sys.platform == "win32" else "setup.new_window.linux"), ""]
    if not routed:
        end.append(t("setup.summary.then" if problems else "setup.summary.done"))
    needs = ["", t("setup.summary.needs")] if problems else []
    lines = [t("setup.summary.ready"), *([f"  \u2713 {' \u00b7 '.join(answers)}"] if answers else []), f"  \u2713 {files}",
             *needs, *(f"  \u2717 {p}{' ' * (column - terminal._width(p))}{f}" for p, f in problems), *end]
    # beside the steps each answer already stands at its step, and the pane is narrow for two columns: a fix
    # goes under its problem
    beside = [t("setup.summary.ready"), f"  \u2713 {files}", *needs,
              *(row for p, f in problems for row in (f"  \u2717 {p}", f"    {f}")), *end]
    step = next(s for s in setup.steps() if s.n == 14)
    # beside the steps, one whose check fails must not stand there as done
    steps = setup.shown(step, failing=failing) if terminal._steps() is not None else None
    with terminal.framed(setup._header(step), setup._esc(step), steps=steps) if steps else contextlib.nullcontext():
        terminal.page(lines, keep=[f for _, f in problems], beside=beside)  # a fix too long for its row goes whole under the problem
    return "done"


def apps(ctx: Ctx) -> Outcome:
    """Your apps (a Mac only): Android, iOS or both; the steps for the others are left out."""
    saved = config.value("source_apps")  # the screen starts on Android apps until a pick is made
    i = terminal.menu(t("setup.apps.ask"), [t(f"setup.apps.{a}") for a in config.SOURCE_APPS],
                      default=config.SOURCE_APPS.index(saved) if saved in config.SOURCE_APPS else 0)
    if i is None:
        return "stop"
    config.set_value("source_apps", config.SOURCE_APPS[i])
    return "done"


STEPS = [
    Step(1, "setup.step.1", language, check=lambda: bool(config.value("language")), answer=lambda: _word("language")),
    Step(15, "setup.step.15", apps, check=lambda: config.value("source_apps") in config.SOURCE_APPS, required=True,
         answer=lambda: t(f"setup.apps.{config.source_apps()}")),
    Step(12, "setup.step.12", migrations,
         check=lambda: (bool(config.value("migrations_dir")) or config.windows_root() is not None)
         and config.migrations_path().is_dir()),
    Step(13, "setup.step.13", during_run),
    Step(14, "setup.step.14", summary),
]
