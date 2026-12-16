"""harmonify install [NAME] [--device SERIAL]: builds a migration's HarmonyOS project again, so the user's own edits
are in, signs it with harmonify's signing files and installs it on a connected HarmonyOS phone. A stopped
migration's project (work/migrated as the AI left it) installs too, with a note that it isn't finished.

The build runs on a copy in `<migration>/harmonify-data/install-build/` without the signing settings the user added
in DevEco Studio: the project itself is only read."""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from harmonify.android.project import SKIP
from harmonify.messages import printable, t
from harmonify.migration import finish, log
from harmonify.migration.layout import Migration
from harmonify.system import files
from harmonify.toolchain import baseline, hvigor, json5
from harmonify.terminal import blocks

LOG = log.logger("install")
BUILD = "install-build"  # in harmonify-data: same disk, private, a short ASCII path
SCRATCH = ".harmonify"  # the build entry's own files, beside the project it builds (hvigor.build)
GENERATED = set(finish.GENERATED)  # build output, at the top and in a module folder (one with a hvigorfile.ts)
LEFT_OUT = SKIP | {"local.properties"}  # never copied: the user's machine settings, editors' and tools' folders


class Refused(Exception):
    """The build copy can't be made safely: the text says why and what to do."""


def _stopped(key: str, stopped: bool) -> str:
    """A refusal's text: for a stopped migration its `.stopped` form, which sends the user back to the migration
    (the project is the AI's working folder, never theirs to fix)."""
    return f"{key}.stopped" if stopped else key


def _ignore(name: str, project: Path, stopped: bool = False):
    """copytree's filter: no generated folders, no machine settings, and no link that leads outside the project (in
    the copy it would still lead there, and the build writes through it: skipped and named, as the Android build
    copy skips links); a junction refuses the copy before anything behind it is read (copytree would walk into
    it). A relative link within the project is copied as a link; one that climbs above the project's top on its
    way, even if it comes back in, is left out: in the copy it would lead to the project itself."""
    root, src = os.path.realpath(project), _shown(_long(project))  # copytree's folders start with `src`

    def leaves(path: str) -> bool:
        if not os.path.islink(path):
            return False
        try:
            real = _shown(os.path.realpath(path))  # copytree's folders carry Windows' long-path prefix
        except OSError:  # Windows follows no link that climbs past the drive's top (WinError 4392): nor would the build
            return True
        target = os.readlink(path)
        climbs = os.path.normpath(os.path.join(os.path.relpath(_shown(os.path.dirname(path)), src), target))
        return os.path.isabs(target) or climbs == os.pardir or climbs.startswith(os.pardir + os.sep) or \
            not _inside(real, root)

    def why(path: str) -> str | None:
        """"outside", "unfollowable" (Windows lets nobody follow it here: the build couldn't either) or None."""
        if leaves(path):
            return "outside"
        return "unfollowable" if os.path.islink(path) and not files.followable(path) else None

    def ignore(folder: str, names: list[str]) -> list[str]:
        for n in names:
            if os.path.isjunction(os.path.join(folder, n)):
                raise Refused(t(_stopped("install.junction", stopped), path=_shown(os.path.join(folder, n)), name=name))
        module = os.path.isfile(os.path.join(folder, "hvigorfile.ts"))
        skipped = {n: w for n in names if n not in LEFT_OUT and (w := why(os.path.join(folder, n)))}
        for n, w in skipped.items():
            _left_out(_shown(os.path.join(folder, n)), w == "outside")
        return [n for n in names if n in LEFT_OUT or (module and n in GENERATED) or n in skipped]
    return ignore


def _left_out(shown: str, outside: bool = True) -> None:
    """Said, so a build that fails without the link is explained."""
    why = "leads outside the project" if outside else "Windows won't let anyone follow here"
    LOG.info(f"install copy: skipped the link {ascii(shown)[1:-1]}, which {why}")
    blocks.say(t("install.link_skipped" if outside else "install.link_unfollowable", path=shown))


def _prune(project: Path, dest: Path) -> None:
    """Each link in the copy judged by where it really leads there (a chain of kept links, a climb, any Windows path
    form the text checks miss): one leading outside the copy is removed and named, again until none is (removing one
    changes where a chain through it leads)."""
    top = _long(dest)
    root = os.path.realpath(top)

    def leaves(path: str) -> bool:
        try:
            return not _inside(os.path.realpath(path), root)
        except OSError:  # Windows follows no link that climbs past the drive's top (WinError 4392): nor would the build
            return True

    while out := {os.path.relpath(p, top): leaves(p) for folder, dirs, names in os.walk(top) for n in dirs + names
                  if os.path.islink(p := os.path.join(folder, n)) and (leaves(p) or not files.followable(p))}:
        for rel, outside in out.items():
            files.remove_tree(dest, rel)  # the link itself, nothing behind it
            _left_out(_shown(os.path.join(_long(project), rel)), outside)


def _inside(real: str, root: str) -> bool:
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _shown(path: str) -> str:
    """A path as the user knows it, without Windows' long-path prefix (a network share's back to \\\\server)."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


def _long(p: Path) -> str:
    """The path copytree gets: Windows' long form (no 260-character limit), as it is elsewhere."""
    if sys.platform == "win32":
        from harmonify.system import win32

        return win32.long_path(p)
    return str(p)


def copy(project: Path, dest: Path, name: str, stopped: bool = False) -> None:
    """`project` copied to `dest` without build output, machine settings or links leading outside it, and the copy's
    build-profile.json5, a regular file, without the user's signing settings. Raises Refused: a junction, a link
    Windows won't make without Developer Mode, or a build-profile.json5 harmonify can't read (never built with the
    user's signing settings)."""
    try:
        shutil.copytree(_long(project), _long(dest), symlinks=True, ignore=_ignore(name, project, stopped))
    except shutil.Error as e:
        for src, _, why in e.args[0]:
            if sys.platform == "win32" and os.path.islink(src):  # 1314: no privilege to make a link
                raise Refused(t(_stopped("install.link_unsupported", stopped), path=_shown(src), name=name)) from None
            raise OSError(f"{src}: {why}") from None
    _prune(project, dest)  # the checks above judge links in the project; this one where they lead in the copy
    profile, given = dest / "build-profile.json5", project / "build-profile.json5"
    real = Path(os.path.realpath(given))  # read where a link leads, never through it (Windows may refuse that)
    if not real.is_file():
        return  # hvigor says what is missing
    raw = real.read_bytes()  # the project's, also when it is a link (skipped above, or one within the project)
    try:
        text = json5.drop_signing(raw.decode("utf-8"))
    except UnicodeDecodeError:
        text = None
    if text is None:
        raise Refused(t(_stopped("install.profile_unreadable", stopped), file=project / "build-profile.json5",
                        name=name))
    if os.path.lexists(profile) and (profile.is_symlink() or text.encode("utf-8") != raw):
        # a new regular file in the copy's place: never written through a link, and a read-only copy (copy2 keeps
        # the mode) is replaced, not opened
        if not profile.is_symlink():
            os.chmod(profile, stat.S_IWRITE | stat.S_IREAD)  # Windows deletes no read-only file
        profile.unlink()
    if not os.path.lexists(profile):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(profile, flags, 0o644), "wb") as f:
            f.write(text.encode("utf-8"))  # bytes: line ends and a BOM as they were


def drop_copy(m: Migration) -> None:
    """The build copy and the build entry's scratch files, never through a link. Raises OSError for a file another
    program holds after the file helper's retries (Windows)."""
    for rel in (BUILD, SCRATCH):
        files.remove_tree(m.data, rel)


def _leftover(m: Migration, name: str) -> None:
    """A killed install's copy deleted first; one another program holds refuses with what to close."""
    try:
        drop_copy(m)
    except OSError as e:
        if getattr(e, "winerror", None) in files.BUSY:
            raise Refused(t("install.in_use", path=_shown(str(e.filename or m.data / BUILD)), name=name)) from None
        raise


@contextlib.contextmanager
def built(m: Migration, name: str, project: Path, stopped: bool = False) -> Iterator[tuple[hvigor.Result, Path]]:
    """The copy of `project` built like the final build (in a run unit, the copy as its project): its Result and the
    copy, which is deleted when the block ends (a leftover of a killed install is deleted first). Raises Refused before any build, finish.FinishError for a build that gave no
    result. Two installs of one migration (two settings folders) never share the copy: its own lock."""
    from harmonify import config
    from harmonify.agent.hmfy import locks

    path = m.records / "install.lock"
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(locks.lock(path, f"install {name}", wait=5, make_folder=False))
        except SystemExit as e:
            if isinstance(e, config.ConfigError):
                raise
            holder = path.read_text(encoding="utf-8", errors="replace").strip() or path.name
            raise config.ConfigError.keyed("lock.busy", holder=holder) from None
        _leftover(m, name)
        try:
            yield _build(m, name, project, stopped)
        finally:
            try:
                drop_copy(m)
            except OSError as e:  # never instead of the result or a Ctrl+C: the next install deletes it, as remove
                LOG.warning(f"the build copy wasn't deleted: {e}")


def _build(m: Migration, name: str, project: Path, stopped: bool) -> tuple[hvigor.Result, Path]:
    if stopped and files.is_link(project):  # again under the run lock: a run since the first check could make it one
        raise Refused(t("install.project_link", name=name, path=project))
    dest = m.data / BUILD
    copy(project, dest, name, stopped)
    files.make_beneath(m.data, SCRATCH)  # the build entry writes there: made here, never through a link
    print(t("install.building"), end=" ", flush=True)
    return build_copy(m, dest), dest


def build_copy(m: Migration, dest: Path) -> hvigor.Result:
    """The build of the copy `dest`, in a run unit."""
    from harmonify.system.processes import Run

    run = Run(m.work)
    run.open()
    try:
        result = finish.build(run, dest)
    finally:
        run.close()
    hap = result.hap.resolve() if result.ok and result.hap else None
    if result.ok and (hap is None or not hap.is_relative_to(dest.resolve())):  # hvigorfile code can name any path
        result = hvigor.Result(False, errors=[f"the build named no app package inside {dest}"])
    return result


def seconds(start: float) -> str:
    from harmonify.cli.migrations import duration

    took = time.monotonic() - start
    return f"{int(took)} s" if took < 60 else duration(took)


class _Usage(Exception):
    pass


def _parse(args: list[str]) -> tuple[str | None, str | None]:
    """(NAME, SERIAL): one optional positional and --device SERIAL / --device=SERIAL; anything else is _Usage."""
    name = device = None
    rest = iter(args)
    for a in rest:
        if a == "--device" or a.startswith("--device="):
            device = a.partition("=")[2] if "=" in a else next(rest, "")
            if not device or device.startswith("-"):
                raise _Usage(t("install.device_bad"))
        elif a.startswith("-") or name is not None or not a.strip():
            raise _Usage("")
        else:
            name = a
    return name, device


def run(args: list[str]) -> int:
    try:
        name, device = _parse(args)
    except _Usage as e:
        blocks.say("\n".join(filter(None, [str(e), t("install.usage")])), err=True)
        return 2
    from harmonify import config
    from harmonify.cli.migrate import _no_box
    from harmonify.migration import index

    if (refused := _no_box()) is not None:  # its build runs in the sandbox: none, no build
        return refused
    with index.shared(f"install {name}" if name else "install"):
        config.settled()  # a config change in progress lands before any setting is read
        try:
            return _install(name, device)
        except Refused as e:
            blocks.say(str(e), err=True)
            return 1


def _name(entry) -> str:
    from harmonify.cli import migrations

    return migrations.continue_command(entry.folder).removeprefix("harmonify migrate ")


def _label(v) -> str:
    """A migration as the picker names it: a stopped one marked as not finished."""
    return t("install.pick.stopped", name=_name(v.entry)) if v.state == "stopped" else _name(v.entry)


def _started(v) -> bool:
    """Stopped after its first run started: the AI's project as it is, installable with the note."""
    return v.state == "stopped" and v.detail != "not-started"


def _entry(name: str | None, pick: str = "install.pick"):
    """The migration to install (its View: done, or stopped after its first run started), or the exit code after
    saying why there is none. `pick`: the question when several match."""
    from harmonify import config, terminal
    from harmonify.cli import migrations
    from harmonify.migration import index, rules

    if name is None:
        found = [v for v in index.views() if (v.state == "done" and v.detail != "final-build-failed") or _started(v)]
        if not found:
            blocks.say(t("install.none"), err=True)
            return 1
    else:
        given = index.find(name)
        if not given:
            if not (names := [e.name for e in index.entries()]):
                raise config.ConfigError.keyed("migrate.unknown_none", name=name)
            raise config.ConfigError.keyed("status.unknown", name=name, names=", ".join(names))
        found = [index.view(e) for e in given]
        if not any(e.name.casefold() == name.casefold() or str(e.folder) == name for e in given):  # the app part
            # done ones, else the newest installable, else the newest: its state is said
            found = [v for v in found if v.state == "done"] or [v for v in found if _started(v)][:1] or found[:1]
    if len(found) > 1:
        names = [_label(v) for v in found]
        if not terminal.is_interactive():
            blocks.say(t("install.choices", names=", ".join(names)), err=True)
            return 1
        # a state column; plain: a colour's reset inside the selected row would end its bar
        marks, width = [migrations.mark(v)[0] for v in found], max(terminal._width(_name(v.entry)) for v in found)
        rows = [f"{terminal.pad(_name(v.entry), width)}   {state}" for v, state in zip(found, marks)]
        if (i := terminal.menu(t(pick), rows)) is None:
            blocks.say(t("install.cancelled"))
            return 130
        found = [found[i]]
    v = index.view(found[0].entry)  # again: the menu may have been open a while
    if v.state in ("running", "waiting", "answer"):  # under another settings folder
        raise config.ConfigError.keyed("lock.migration_running", name=v.entry.name)
    if rules.blocked(v):  # missing, unavailable, newer, duplicate, or a name harmonify refuses
        blocks.say(migrations.hint(v) or "", err=True)
        return 1
    if v.state == "stopped" and v.detail == "not-started":  # only the template: nothing migrated yet
        blocks.say(t("install.unfinished", name=_name(v.entry)), err=True)
        return 1
    return v


def project_of(m: Migration, shown: str, stopped: bool) -> Path | None:
    """The migration's HarmonyOS project folder, or None after saying why it can't be built."""
    from harmonify.migration import records

    project = finish.project_dir(m)
    moves = [r for r in records.read(m) if r.get("type") in ("finishing", "finish")]
    last = moves[-1] if moves else {}
    if not stopped and project == finish.target(m) and not (
            last.get("type") == "finish" and Path(str(last.get("project", ""))).name == project.name):
        blocks.say(t("install.unfinished", name=shown), err=True)  # the finish midway: project_dir names it then too
        return None
    if stopped and files.is_link(project):  # the AI's link: never followed
        blocks.say(t("install.project_link", name=shown, path=project), err=True)
        return None
    if not project.is_dir():
        blocks.say(t(_stopped("install.no_project", stopped), name=shown, path=project), err=True)
        return None
    return project


def _install(name: str | None, device: str | None) -> int:
    """Below the shared lock: the migration, doctor's checks, then the build, the phone, signing and the install under
    the migration's run lock taken shared (a rebuild is not a run)."""
    from harmonify import doctor, terminal
    from harmonify.cli import doctor as doctor_cli
    from harmonify.devices.servers import start_servers
    from harmonify.migration import layout, rules

    v = _entry(name)
    if isinstance(v, int):
        return v
    stopped = v.state == "stopped"
    m, shown = Migration(v.entry.folder), _name(v.entry)
    from harmonify.migration import fix

    if fix.interactive(m):  # the project may hold part of a fix until that work goes on: nothing is installed
        blocks.say(t("install.follow_up_open", name=shown), err=True)
        return 1
    record = layout.open(m.folder)[1]
    if (project := project_of(m, shown, stopped)) is None:
        return 1
    if stopped:
        blocks.say(t("install.stopped_note", name=shown))
    if failures := doctor.install_failures():
        doctor_cli.print_lines(failures)
        return 1
    run_ = record.get("run") if isinstance(record.get("run"), dict) else {}
    for line in rules.tools_lines(shown, run_, rules.tools_today(), "install.tools_changed"):  # type: ignore[arg-type]
        blocks.say(line)  # no question
    start_servers(LOG.info, "hdc")  # as migrate does: the server gets the allowed list, the first listing is whole
    if not terminal.is_interactive() and isinstance(code := _phone(device), int):  # no question can be asked
        return code  # later: refused before a build that would be wasted
    with layout.take_run_lock(m, "install", wait=1, shared=True):
        start = time.monotonic()
        try:
            with built(m, shown, project, stopped) as (result, copy_):
                if not result.ok:
                    print()
                    _build_failed(result, project, shown, stopped)
                    return 1
                print(t("install.built", time=seconds(start)))  # ends the "Building…" line
                assert result.hap is not None
                return _to_phone(m, record, shown, result.hap, copy_, device)
        except finish.FinishError as e:  # no result (the build lock busy, a time limit, no network): not the code
            print()
            blocks.say("\n".join([t("install.build_failed"), e.why]), err=True)
            return 1


def _build_failed(result: hvigor.Result, project: Path, name: str, stopped: bool,
                  then: str = "install.build_failed.next") -> None:
    """hvigor's error lines as they are, with harmonify's own lines around them; the API-21 lines get one customer
    line, not the agent's paragraph. A stopped migration's project is the AI's to fix: continuing it, not an edit.
    `then`: what to do after the fix."""
    advice = [t("install.api21", api=result.min_api)] if result.api and not stopped else []  # an edit: a stopped one's project is the AI's
    nxt = t("install.build_failed.stopped", name=name) if stopped else t(then, project=project, name=name)
    blocks.say(t("install.build_failed"), err=True)
    if hvigor_lines := [*result.errors, *result.api]:
        print("\n".join(hvigor_lines), file=sys.stderr)  # hvigor's own lines as they are
    blocks.say("\n".join([*advice, nxt]), err=True)


def _why(d) -> str | None:
    """Why `install` can't use the listed HarmonyOS phone `d`; None: it can."""
    from harmonify.devices import matching

    if d.state.lower() == "unauthorized":
        return t("install.unusable_unauthorized", serial=d.serial)
    if not d.ready or d.api is None:
        return t("install.unusable_offline", serial=d.serial)
    if d.api < matching.MIN_API:
        return t("device.old_api", serial=d.serial, api=d.api)
    return None


def _phone(device: str | None) -> str | int:
    """The serial of the HarmonyOS phone to install on, or the exit code. `device`: that one (refused when it isn't
    connected or can't be used). Several: a menu. None usable: a wait in a terminal, naming each connected phone it
    can't use and why; outside one, the refusal."""
    from harmonify import terminal
    from harmonify.devices import matching

    found = matching.listed("harmonyos")
    why = {d.serial: w for d in found if (w := _why(d)) is not None}
    usable = sorted(d.serial for d in found if d.serial not in why)
    if device is not None:
        if device not in {d.serial for d in found}:
            blocks.say(t("install.device_missing", serial=device, serials=", ".join(d.serial for d in found)),
                       err=True)
            return 1
        if device in why:
            blocks.say(why[device], err=True)
            return 1
        return device
    if len(usable) == 1:
        return usable[0]
    if len(usable) > 1:
        if not terminal.is_interactive():
            blocks.say(t("install.phones", serials=", ".join(usable)), err=True)
            return 1
        if (i := terminal.menu(t("install.pick_phone"), [printable(s) for s in usable])) is None:
            blocks.say(t("install.cancelled"))
            return 130
        return usable[i]
    if not terminal.is_interactive():
        blocks.say("\n".join([*why.values(), t("install.no_phone")]), err=True)
        return 1
    shown: list[str] = []

    def poll() -> str | None:
        found = matching.listed("harmonyos")
        lines = [w for d in found if (w := _why(d)) is not None]
        if lines and lines != shown:  # a phone it can't use, or its reason changed: said at once
            blocks.say("\n".join(lines))
        shown[:] = lines
        ready = sorted(d.serial for d in found if _why(d) is None)
        return ready[0] if ready else None

    got = terminal.wait(t("install.connect"), poll, every=2.0, typed=False)
    if got is None:
        blocks.say(t("install.cancelled"))
        return 130
    return got


def _signing(record: dict, shown: str, serial: str, refused: object = None):
    """The signing choice for the phone `serial` (signing.choose, with its UDID), or the exit code. A phone the
    profile doesn't list, or no profile for this app, gets the line and the updated-profile flow in a terminal; so
    does a phone that `refused` the last install for that (9568423), when its device ID can be read."""
    from harmonify import signing, terminal
    from harmonify.cli import signing_flow
    from harmonify.devices import matching

    run_ = dict(record["run"]) if isinstance(record.get("run"), dict) else {}
    udid = matching.udid(serial)
    if refused is not None and not udid:  # a profile can't be checked without it
        blocks.say(t("install.udid_unread"), err=True)
        return 1
    choice = refused or signing.choose(run_, [udid] if udid else ())
    if isinstance(choice, signing.Trouble) and choice.problem in ("phone_not_in_profile", "profile_missing"):
        blocks.say(t("install.not_in_profile", serial=serial, udid=udid or "?"))
        key = signing.key_facts((signing.state() or {}).get("key"))
        if not terminal.is_interactive():
            blocks.say(t("install.profile_terminal", name=shown), err=True)
            return 1
        if key is None:
            blocks.say(signing.describe(choice), err=True)
            return 1
        bundle = run_.get("bundle")
        given = signing_flow.give_pair(key, bundle=bundle if isinstance(bundle, str) and bundle else None,
                                       udid=udid or None, serial=serial, hint=str(record.get("app_id") or "") or None)
        if given is None:
            blocks.say(t("install.cancelled"))
            return 130
        choice = signing.choose(run_ | signing.Choice(given[0].kid, given[1].pid, given[1].bundle).as_run(),
                                [udid] if udid else ())
    if isinstance(choice, signing.Trouble):
        blocks.say(t("install.signing_failed", why=signing.describe(choice)), err=True)
        return 1
    return choice


def _to_phone(m: Migration, record: dict, shown: str, hap: Path, copy_: Path, device: str | None) -> int:
    """Signs and installs the built `hap` until the phone confirms it; what the installer says decides: an
    app harmonify didn't install asks whether to replace it (default No), a phone gone waits for one again, anything
    else is said."""
    from harmonify import masking, signing, terminal
    from harmonify.agent.hmfy.settings import hm_lock
    from harmonify.devices import matching
    from harmonify.migration import hap_install
    from harmonify.migration.phones import add_signer

    allowed, chosen, again = "", None, ""  # allowed: the one phone the user let harmonify replace an app on
    refused = None  # the phone's "not in the profile" refusal (9568423): asks for a new profile
    while True:
        serial = again or _phone(device)  # after a yes: the same phone, never the menu or another phone
        again = ""
        if isinstance(serial, int):
            return serial
        if chosen is None or chosen[0] != serial:
            choice, refused = _signing(record, shown, serial, refused), None
            if isinstance(choice, int):
                return choice
            try:
                chosen = serial, choice, signing.load(choice.kid, choice.pid)
            except signing.SigningSetupError as e:
                blocks.say(t("install.signing_failed", why=signing.describe(e.trouble) if e.trouble else str(e)),
                           err=True)
                return 1
        _, choice, signer = chosen
        print(t("install.phone", serial=serial), end=" ", flush=True)
        with masking.activate(add_signer(masking.Mask(), signer)):
            out = hap_install.install(hap, root=copy_.resolve(), signer=signer, bundle=choice.bundle, serial=serial,
                                      lock_path=hm_lock(serial), choice=choice, replace_ok=allowed == serial,
                                      log=LOG.info, migration=m.name, held_to=baseline.read(m.data))
        LOG.info(f"install of {m.name} on {serial}: " + ("installed" if out.ok else f"{out.why}: {out.text[:300]}"))
        print(t("install.phone_done") if out.ok else "")  # ends the "Installing…" line
        if out.replaced and allowed != serial:  # a migration phone's, without asking; failed after it too
            blocks.say(hap_install.replaced_line(serial, choice.bundle, out.removed))
        if out.ok:
            return 0
        if out.why == "not_ours" and allowed != serial:
            if not terminal.is_interactive():
                blocks.say(t("install.replace_terminal", serial=serial, app=choice.bundle, name=shown), err=True)
                return 1
            if not terminal.confirm(t("replace.ask", kind=t("device.kind.harmonyos"), serial=serial,
                                      app=choice.bundle), default=False):
                blocks.say(t("install.kept"))
                return 1
            allowed = again = serial
        elif out.why == "missing" and not any(d.serial == serial and d.ready for d in matching.listed("harmonyos")):
            continue  # unplugged: the phone wait again
        elif out.why == "signing" and out.trouble is not None and out.trouble.problem == "phone_not_in_profile":
            chosen, refused, again = None, out.trouble, serial  # a new profile, then this phone again
        elif out.why == "signing":
            why = signing.describe(out.trouble) if out.trouble is not None else out.text
            blocks.say(t("install.signing_failed", why=why), err=True)
            return 1
        else:
            why = t("install.why.storage") if out.why == "storage" else out.text
            blocks.say(t("install.phone_failed", why=why), err=True)
            return 1
