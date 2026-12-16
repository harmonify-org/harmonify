"""harmonify uninstall: removes harmonify's own files, settings, saved passwords and its AI sign-in, after showing them
and asking (default No). Keeps every migration. Needs a terminal; refused when elevated or root and while a migration
runs. Every step can be repeated: a second run removes what a killed first one left."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

from harmonify import cache, config, signing, terminal, toolchain, update
from harmonify import uninstall as un
from harmonify.ai import backend, session_log
from harmonify.cli import migrations
from harmonify.cli.setup import refuse_elevated
from harmonify.devices import phone_state
from harmonify.messages import Key, printable, t
from harmonify.migration import index, phones
from harmonify.migration.scaffold import size as shown_size
from harmonify.system import files, host, secret_store
from harmonify.terminal import blocks

ACCOUNTS = {"gpt": "ChatGPT", "claude": "Claude"}  # the user's own sign-in each AI tool keeps
DOT = "  · "  # also consent.py's points: its pinned texts


def _store() -> Key:
    from harmonify import doctor

    return doctor._store()


def _ledger() -> list[str]:
    names = config._load(config.config_file()).get(secret_store.LEDGER)
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def run(args: list[str]) -> int:
    if args:
        from harmonify.cli import _unknown

        return _unknown(" ".join(["uninstall", *args]))
    if not terminal.is_interactive():
        raise terminal.NotATerminal(t("uninstall.need_terminal"))
    if refuse_elevated():
        return 1
    state = _root_state()  # read once: the question and what goes act on the same answer
    with contextlib.ExitStack() as held:
        if not state[0] and config.config_path().is_dir():  # nothing runs without it; none is made for the lock
            held.enter_context(index.shared("harmonify uninstall"))
            if (running := index.running()) is not None:
                raise config.ConfigError.keyed("lock.migration_running", name=running.name)
        return _uninstall(held, state)


def _root_state() -> tuple[bool, str]:
    """Windows: (whether nothing in %ProgramData%\\Harmonify, which holds everything harmonify keeps, is this account's
    to read or remove, the "left" line saying why; "" for none). It is not when another account owns it (one Windows
    account per PC), it is open to others (never taken over or repaired: only named), it isn't there, or the
    ProgramData lookup failed. Then only the program and its Path entry go, and nothing there is read (a read would
    refuse, or make the folder). adb's own key stays in the profile's .android: adb's fixed place, not a folder of
    harmonify's."""
    try:
        root = config.windows_root()
    except config.ConfigError as e:
        return True, DOT + terminal.error_text(e)
    if root is None or not os.path.lexists(root):
        return root is not None, ""
    if (key := config.root_problem(root)) is None:
        return False, ""
    why = "uninstall.why.root_taken" if key == "config.root_taken.windows" else "uninstall.why.root_open"
    return True, DOT + t("uninstall.left.folder", path=root, why=t(why))


def _goes(f: un.Folder) -> bool:
    """Whether `f` would be deleted: a container (kind root) only when nothing but its marker and its marked children
    is in it (un.delete). Windows' root is gathered on every run, so one kept for its migrations isn't asked about
    again."""
    if f.kind != "root":
        return True
    try:
        names = set(os.listdir(f.path)) - {files.MARKER}
    except OSError:
        return False
    return names <= {c.path.name for c in f.children}


def _uninstall(held: contextlib.ExitStack, state: tuple[bool, str]) -> int:
    elsewhere, root_left = state
    home = Path.home()
    settings = None if elsewhere else config.config_path()
    tools = [] if elsewhere else [toolchain.tools_path()]
    program = update.program() or config.program_dir()
    windows = sys.platform == "win32"
    # Windows removes the program folder after harmonify exits, through the installer's helper
    # folders the tools were left in (cache.left_in_place) go too, only when harmonify made them (marked)
    left_tools = [] if elsewhere else [p for p in cache.left_in_place(emptied=True) if files.marked(p) == "tools"]
    root = [] if elsewhere or (r := config.windows_root()) is None else [r]  # Windows: everything else in it too
    folders = un.gather([*tools, *left_tools, *([settings] if settings else []), *root, *([] if windows else [program])])
    for f in folders:  # kept whole: harmonify's own files in it stay too, and the user should know
        if f.path == settings and f.why == "uninstall.why.not_marked":
            f.why = "uninstall.why.settings_not_marked"
    helper = program if windows and files.marked(program) == "program" else None
    entries = [] if elsewhere else index.views()
    views = [v for v in entries if v.state not in ("missing", "unavailable")]
    migrations_dir = None if elsewhere else config.migrations_path()
    protected = [*(v.entry.folder for v in entries), *([migrations_dir] if migrations_dir else []), home]  # a missing one's folder may come back
    if helper is not None and un.holds_migration(helper, protected):  # the helper checks only the marker
        folders.append(un.Folder(helper, "program", "uninstall.why.migrations"))
        helper = None
    saved = signing.saved_files() if settings and settings.is_dir() else []
    ledger = [] if elsewhere else _ledger()
    changes = [] if elsewhere else un.system_changes()
    tools_ai = [backend.get(n) for n in backend.TOOLS]
    deleted = [f for top in folders for f in ([*top.children, top] if top.kind == "root" else [top]) if not f.why]
    own = [f for f in deleted if _goes(f)]  # a container that stays (holding migrations) is nothing to ask about

    if own or helper or ledger:
        _show(helper, deleted, ledger, views, migrations_dir, _sandboxes(changes) if windows else [],
              windows and any(str(c.get("what")).startswith("label:") for c in changes))
        if not terminal.confirm("", default=False, yes=t("uninstall.yes"), done=t("uninstall.done_label")):
            return 1
        dest = None
        if saved:
            base = host.downloads_dir() / "harmonify-signing"
            if terminal.confirm(t("uninstall.save_ask", folder=base), default=True):
                doomed = [f.path for f in deleted] + ([helper] if helper else [])
                while True:  # never into a folder about to be deleted
                    typed = terminal.text(f"[{base}] ", default=str(base))
                    # the offered folder as offered (Enter); only a typed or dropped answer is decoded
                    chosen = Path(os.path.abspath(os.path.expanduser(terminal.answer_path(typed)))) \
                        if typed and typed.strip() and typed != str(base) else base
                    if not un.inside_any(chosen, doomed):
                        break
                    blocks.say(t("uninstall.save_inside", folder=chosen), err=True)
                    if chosen == base:  # the offered folder itself (or no answer at all): stop, nothing deleted
                        return 1
                base = chosen
                try:  # nothing is deleted before every copy is checked
                    dest = un.save_signing(saved, base)
                except OSError as e:  # macOS's privacy setting named, never "free space"
                    blocks.say(t("privacy.folder_write.macos", path=base, folder=folder)
                               if (folder := host.privacy_folder(e.filename or base, e)) else
                               t("uninstall.save_failed", folder=base, reason=e.strerror or e), err=True)
                    return 1
                protected.append(dest)  # and a folder holding it is kept, whatever else
        if not elsewhere:  # the migrations stay: their sessions harmonify was closed during leave the AI tools' folders
            session_log.sweep((v.entry.folder for v in views), backend.every(),
                              wait=1)  # a report rebuild holds a run lock a moment
        left = _remove(held, folders, protected, [*tools, *left_tools], ledger, changes, helper, program, home,
                       elsewhere)
    else:  # nothing of harmonify's is left (a second run): only what stays is said
        dest, left = None, [DOT + t("uninstall.left.folder", path=f.path, why=t(f.why)) for f in folders if f.why]

    out = [t("uninstall.done" if own or helper or ledger else "uninstall.nothing")]
    if migrations_dir and migrations_dir.is_dir():
        from harmonify import setup

        out.append(DOT + t("uninstall.left.migrations", folder=migrations_dir, n=setup.position(12)))
    if dest is not None:
        out.append(DOT + t("uninstall.left.signing", folder=dest))
    for c in changes:
        what = c.get("what")
        if what == "long_paths":
            out.append(DOT + t("uninstall.left.longpaths"))
        elif what in ("hypervisor_platform", "whpx"):
            out.append(DOT + t("uninstall.left.whpx"))
        elif str(what).startswith(("appcontainer:", "label:")):  # undone by _remove, or a "left" line from there
            pass
        elif what == "udev_rule":
            if os.path.lexists(str(c.get("path", ""))):  # one the user already removed isn't left
                out.append(DOT + t("uninstall.left.udev", path=c.get("path", "")))
        else:
            out.append(f"{DOT}{what}: {c.get('undo', '')}")
    out += left + ([root_left] if root_left else [])
    out += [DOT + t("uninstall.left.ai", tool=b.tool, account=ACCOUNTS.get(b.name, b.provider))
            for b in tools_ai if b.program() is not None]
    if any(b.driver == "codex" and b.program() is not None for b in tools_ai):
        out.append(DOT + t("uninstall.left.codex_sandbox"))
    blocks.say("\n".join(out))
    return 0


def _show(helper: Path | None, deleted: list[un.Folder], ledger: list[str], views: list[index.View],
          migrations_dir: Path | None, sandboxes: list[str] = (), labels: bool = False) -> None:
    """Above the question: the bold question, then what goes (its consequences under it) and the migrations that stay,
    their notes said once."""
    w = blocks.columns()

    def item(text: str, path: Path) -> list[str]:  # its folder after it, grey
        where = f"({terminal.short_path(path)})"
        return blocks.painted(blocks._hang(DOT, blocks._breaks(f"{text} {where}", ()), w), [(where, "grey")])

    goes = item(t("uninstall.program"), helper) if helper else []
    for f in sorted(deleted, key=lambda f: ("program", "tools").index(f.kind) if f.kind in ("program", "tools") else 2):
        if f.kind == "tools":
            goes += item(t("uninstall.tools", size=shown_size(un.size(f.path))), f.path) + \
                blocks._hang(DOT, t("uninstall.tools_again"), w)
        elif f.kind == "settings":
            goes += item(t("uninstall.settings"), f.path) + blocks._hang(DOT, t("uninstall.settings_again"), w)
            if any(v.entry.project_signing == "1" for v in views):  # their projects point into this folder
                goes += blocks._hang(DOT, t("uninstall.project_signing"), w)
        elif f.kind == "program":
            goes += item(t("uninstall.program"), f.path)
        elif f.kind != "root":
            goes += blocks._hang(DOT, blocks._breaks(terminal.short_path(f.path), ()), w)
    if ledger:
        goes += blocks._hang(DOT, t("uninstall.passwords", store=_store()), w)
    goes += [row for name in sandboxes for row in blocks._hang(DOT, t("uninstall.sandbox", name=name), w)]
    if labels:
        goes += blocks._hang(DOT, t("uninstall.labels"), w)
    stays: list[str] = []
    if views:
        head = t("uninstall.keeps_one") if len(views) == 1 else t("uninstall.keeps", n=len(views))
        where = t("uninstall.container_kept", folder=terminal.short_path(migrations_dir)) if migrations_dir else ""
        stays = blocks.painted(terminal.wrap(f"{head} {where}".rstrip(), w), [(where, "grey")])
        marks = [migrations.mark(v) for v in views]
        names = max(terminal._width(printable(v.entry.name)) for v in views)
        states = max(terminal._width(state) for state, _ in marks)
        for v, (state, colour) in zip(views, marks):  # padded outside the colour codes
            stays.append(f"  {terminal.pad(printable(v.entry.name), names)}   {terminal.paint(state, colour)}"
                         f"{' ' * (states - terminal._width(state))}   "
                         f"{terminal.paint(shown_size(un.size(v.entry.folder)), 'grey')}")
        one = "_one" if len(views) == 1 else ""
        if any(v.state == "stopped" for v in views):
            stays += blocks._hang(DOT, t(f"uninstall.unfinished{one}"), w)
        stays += blocks._hang(DOT, t(f"uninstall.key_copies{one}"), w)
    title = [terminal.paint(row, "bold") for row in terminal.wrap(t("uninstall.ask"), w)]
    print("\n".join(blocks.screen(title, [t("uninstall.deletes"), *goes] if goes else [], stays)), flush=True)


def _remove(held: contextlib.ExitStack, folders: list[un.Folder], protected: list[Path], tools: list[Path],
            ledger: list[str], changes: list[dict[str, object]], helper: Path | None, program: Path,
            home: Path, elsewhere: bool) -> list[str]:
    """Below the question, in an order a kill can't spoil: the phones' screens, what harmonify started, its passwords,
    then the folders (the settings folder, holding the password list, after the others; harmonify itself last).
    Returns the "left" lines."""
    # the phones' screens first: the settings folder holds the only record of their own setting, and the restore may
    # use the tool folder's hdc or adb before its servers are stopped
    kept, files_left = ([], []) if elsewhere else phones.restore_connected()[1:]  # elsewhere: nothing in the root is read
    left = [DOT + t(f"uninstall.left.screen.{e['kind']}", phone=t(
        "device.name.harmonyos" if e["kind"] == "harmonyos" else "device.name.android_phone", serial=e["serial"]))
        for e in kept if e["setting"] in phone_state.SCREEN.values()]
    # the AI's test files that changed on a phone, and those on a phone not reached (their records go now)
    left += [DOT + line for line in ([] if elsewhere else phones.left_lines(files_left, uninstall=True))]
    # the AI's settings (hmfy src-setting), per phone; harmonify's emulator goes with the tool folder
    changed: dict[tuple[str, str], list[str]] = {}
    for e in kept:
        if e["setting"] not in phone_state.SCREEN.values() and e["serial"] != "emulator":
            changed.setdefault((e["kind"], e["serial"]), []).append(e["setting"].replace("/", " "))
    left += [DOT + t("uninstall.left.settings", settings=", ".join(names), phone=t(
        "device.name.harmonyos" if kind == "harmonyos" else "device.name.android_phone", serial=serial))
        for (kind, serial), names in changed.items()]
    if not elsewhere and sys.platform == "darwin":  # the iPhone's record is in the settings folder
        from harmonify.ios import device

        if name := device.forget_iphone():
            left.append(DOT + t("uninstall.left.iphone", name=name))
    if not elsewhere:  # its namespace sweep reads the settings folder (`tools` is empty then anyway)
        un.stop_started(*tools)  # before any folder goes: a running server's program is in it
    left += _remove_sandbox(changes)  # before the settings folder, which holds its record
    for name in ledger:
        try:
            secret_store.delete(name)
        except secret_store.SecretStoreError as e:
            left.append(DOT + t("uninstall.left.secrets", store=_store(), reason=e))
            break
    kept: list[un.Folder] = []
    for f in folders:
        if sys.platform == "win32" and f.kind in ("settings", "root"):
            held.close()  # Windows can't delete a locked file: the shared lock goes just before its folder
        kept += un.delete(f, [*protected, *(k.path for k in kept)])
    if helper is not None:  # pragma: no cover - Windows only; the VM check runs it
        left += _windows_helper(helper)
    elif not os.path.lexists(program):
        un.remove_link(home, program)
        left += [DOT + t("uninstall.left.rc", path=rc) for rc in un.remove_rc_lines(home)]
    left += [DOT + t("uninstall.left.folder", path=f.path, why=t(f.why)) for f in kept]
    return left


def _sandboxes(changes: list[dict[str, object]]) -> list[str]:
    """The AppContainer profiles harmonify made (system.box.windows), by name."""
    return [str(c.get("name")) for c in changes if str(c.get("what")).startswith("appcontainer:") and c.get("name")]


def _remove_sandbox(changes: list[dict[str, object]]) -> list[str]:
    """Deletes harmonify's AppContainer profiles (Windows removes their firewall rules with them); a "left" line for
    each Windows didn't delete."""
    if sys.platform != "win32":
        return []
    from harmonify.system.box import windows

    # older Windows' labels, from the records uninstall read: none from a root it may not read
    labelled = any(str(c.get("what", "")).startswith(windows.LABEL + ":") for c in changes)
    left = [DOT + t("uninstall.left.label", what=what) for what in (windows.unlabel() if labelled else ())]
    return left + [DOT + t("uninstall.left.sandbox", name=name, reason=f"{hr:#010x}")
                   for name in _sandboxes(changes) if (hr := windows.delete_profile(name))]


def _windows_helper(p: Path) -> list[str]:  # pragma: no cover - Windows only; the VM check runs it
    """The installer's copy in %TEMP% removes the program folder, the Path entry and the toast identity once
    harmonify has exited; a record says so at the next start if it never ran."""
    # the user's own temp folder: %ProgramData%\Harmonify\tmp (tempfile's on Windows) is deleted above
    copy = Path(os.environ.get("TEMP") or tempfile.gettempdir()) / f"harmonify-uninstall-{os.getpid()}.ps1"
    try:
        shutil.copyfile(p / "install.ps1", copy)
        update.write_helper(p, "uninstall")
        update.start_helper(*update.helper_command(copy, update.our_pids(), p, None, uninstall=True))
    except OSError:
        return [DOT + t("uninstall.left.folder", path=p, why=t("uninstall.why.other_files"))]
    return []
