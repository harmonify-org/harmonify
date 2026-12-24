"""The end of a run: harmonify's own final build, signing and install (step 7, `final_build`), then the project moved
to `<AppName>-HarmonyOS/` and the source copies deleted (step 8, `finish`). Both are repeatable: what is left is read
from the run records (`pending`), never from JOURNAL.md, and `done` is recorded only after step 8."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Literal, NamedTuple

from harmonify import config, masking, messages, signing
from harmonify.ai import backend
from harmonify.agent.hmfy import verdicts
from harmonify.agent.hmfy.settings import hm_lock
from harmonify.devices import matching
from harmonify.messages import t
from harmonify.migration import (endings, features, hap_install, in_place, inspection, installs, issues, layout, log,
                                 pause, project_signing, records)
from harmonify.migration.activity import State, Step
from harmonify.migration.layout import Migration
from harmonify.system import env as system_env
from harmonify.system import files, network
from harmonify.toolchain import baseline, formatter, hvigor, json5

if TYPE_CHECKING:
    from harmonify.migration.phones import Phones
    from harmonify.system.processes import Run

LOG = log.logger("finish")
GENERATED = ("oh_modules", ".hvigor", "build")  # build output: deleted before the final build and before the move
ENDINGS = ("done", "no-progress", "final-build-failed")  # the run-end reasons of a finished migration
NOT_DONE = ("harmonify's final build failed. Run hmfy build and fix every error it shows; harmonify writes DONE "
            "again after your next round when every row is closed.")
REFUSED = ("harmonify's final install of the app failed: {why}. If hmfy install still fails with it, fix the cause in "
           "./migrated, then run hmfy build and hmfy install. A feature that used what you take out must work another way: "
           "change its code too, check it again and give its row a new verdict. harmonify writes DONE again after your "
           "next round when every row is closed.")
BUILD_SECONDS = 3600  # the build lock's wait, ohpm and hvigor together
STORAGE_GAPS = (30, 60, 120, 300)  # a full phone is tried again at the network wait's gaps, then every 5 minutes
EMPTY = hashlib.sha256().hexdigest()  # the snapshot of a missing folder, or of one holding only build output
NETWORK = re.compile(r"\b(ENOTFOUND|ECONNREFUSED|ECONNRESET|ECONNABORTED|ENETUNREACH|EPROTO|DEPTH_ZERO_SELF_SIGNED_CERT)\b"
                     r"|socket disconnected before secure TLS connection|Verify SSL Certificate Error"
                     r"| (407|502|503|504)\( ")
NOT_FOUND = re.compile(r" 404\( ")


class Pending(NamedTuple):
    """What a stopped run still has to do before it is finished: "install" (and step 8), "check" (the code check of
    the installed build, stopped in its wait, and step 8) or "step8", and the ending it was finishing with."""

    step: Literal["install", "check", "step8"]
    ending: str
    snapshot: str = ""  # the installed snapshot a resumed check reads


class FinishError(Exception):
    """Step 7 or 8 couldn't complete: `path`, why (the OS's or the build's words) and the text's key (finish.failed,
    finish.in_use or finish.target_exists). `after`: the ending step 7 was finishing ("" in step 8); `build`: the
    final build gave no result or couldn't run, which the project itself can cause (`build_stopped_before`)."""

    def __init__(self, path: Path | str, why: str, key: str = "finish.failed", build: bool = False):
        super().__init__(f"{path}: {why}")
        self.path, self.why, self.key, self.after, self.build = str(path), why, key, "", build

    def text(self, name: str) -> str:
        return t(self.key, name=name, path=self.path, why=self.why)


def _os_error(e: OSError, path: Path) -> FinishError:
    """An OSError of a delete or the move: a file another program holds (Windows, after the file helper's retries)
    gives finish.in_use, anything else finish.failed."""
    busy = getattr(e, "winerror", None) in files.BUSY
    return FinishError(e.filename or path, e.strerror or str(e), "finish.in_use" if busy else "finish.failed")


def target(m: Migration) -> Path:
    """`<folder>/<AppName>-HarmonyOS`: the app part of the migration folder's name (ASCII letters, digits, - and _),
    so hvigor builds there and every shell takes it."""
    return m.folder / f"{m.name.rpartition('_')[0] or m.name}-HarmonyOS"


def project_dir(m: Migration) -> Path:
    """Where the migrated project is: at the top once step 8 moved it there (a `finish` record naming it, or a
    `finishing` record with the folder being what the last final build built), else work/migrated, missing or not. A
    user's folder of that name is never taken for the project. The record's name, not its path: the migrations folder
    may have moved."""
    top = target(m)
    if os.path.lexists(m.work / "migrated") or not top.is_dir():
        return m.work / "migrated"
    recs = records.read(m)
    since = _since_done(recs)
    # PureWindowsPath: a migration finished on Windows and opened here names it with backslashes
    moved = _put_there(recs, top) or (any(r.get("type") == "finishing" for r in since) and _ours(m, since))
    return top if moved else m.work / "migrated"


def _put_there(recs: list[dict], top: Path) -> bool:
    """A `finish` record names `top`: step 8 put the project there once."""
    return any(r.get("type") == "finish" and PureWindowsPath(str(r.get("project", ""))).name == top.name for r in recs)


def _since_done(recs: list[dict]) -> list[dict]:
    """The records after the last finished run's end: earlier runs' finish records don't count."""
    ends = [i for i, r in enumerate(recs) if r.get("type") == "run-end" and r.get("reason") in ENDINGS]
    return recs[ends[-1] + 1:] if ends else recs


def pending(m: Migration) -> Pending | None:
    """What is left of steps 7 and 8, from the records: a `finishing` record, or the project at the top without a
    `finish` record, is step 8; a `final-install ok` for the project as it is now is the code check until it has a
    result, then step 8; a `final-build ok` alone, or a step 7 that ended finish-failed with no round since, is the
    install, unless the last one was refused for what the project says. None: a round decides what comes next."""
    recs = _since_done(records.read(m))
    if fin := [r for r in recs if r.get("type") == "finishing"]:
        return Pending("step8", str(fin[-1].get("ending") or "done"))
    if not os.path.lexists(m.work / "migrated"):
        if not any(r.get("type") == "finish" for r in records.read(m)) and _ours(m, recs):
            ok = any(r.get("type") == "final-install" and r.get("ok") is True for r in recs)
            return Pending("step8", "done" if ok else "final-build-failed")
        return None
    if files.is_link(m.work / "migrated"):  # never hashed through: step 7 refuses it
        return None
    builds = [r for r in recs if r.get("type") == "final-build"]
    if not builds or builds[-1].get("ok") is not True or builds[-1].get("snapshot") != \
            endings.project_snapshot(m.work / "migrated"):
        return _step7_failed(m, recs)
    snap = builds[-1]["snapshot"]
    ending = "no-progress" if builds[-1].get("after") == "no-progress" else "done"
    tries = [r for r in recs if r.get("type") == "final-install" and r.get("snapshot") == snap]
    if tries and tries[-1].get("why") == "project":
        return None
    installed = any(r.get("ok") is True for r in tries)
    if installed and not inspection.checked(m, snap):
        return Pending("check", ending, snap)
    return Pending("step8" if installed else "install", ending)


def _ours(m: Migration, recs: list[dict]) -> bool:
    """The folder at the top is what the last final build built (its snapshot), not a folder of the user's of that
    name that a removed work/migrated would otherwise expose."""
    builds = [r for r in recs if r.get("type") == "final-build"]
    snap = builds[-1].get("snapshot") if builds else ""
    return snap not in ("", EMPTY) and target(m).is_dir() and snap == endings.project_snapshot(target(m))


def _step7_failed(m: Migration, recs: list[dict]) -> Pending | None:
    """The install's step when the last finish-failed run-end came from step 7 (it keeps `after`), no round ran since
    and no final build failed since (that one goes back to the AI)."""
    ends = [i for i, r in enumerate(recs) if r.get("type") == "run-end" and r.get("reason") == "finish-failed"]
    if not ends or (end := recs[ends[-1]]).get("after") not in ("done", "no-progress"):
        return None
    if end.get("n") != records.last_round(m) or any(r.get("type") == "final-build" and r.get("ok") is False
                                                     for r in recs[ends[-1] + 1:]):
        return None
    return Pending("install", str(end["after"]))


def build_stopped_before(m: Migration) -> bool:
    """The last finish-failed run-end came from the final build (`build`): a second such stop in a row goes back to
    the AI (`build_back`), so a cause in the project (an hvigorfile that hangs, a file it made unreadable, a registry
    host it made up) never stops every continue."""
    ends = [r for r in _since_done(records.read(m)) if r.get("type") == "run-end" and r.get("reason") == "finish-failed"]
    return bool(ends) and ends[-1].get("build") is True


def build_back(m: Migration, state: State, after: str, e: FinishError) -> Literal["back", "failed"]:
    """A final build that stopped the run twice is recorded as failed, with its reason, and JOURNAL.md's first line
    says so: the next continue gives the AI a round (finish.pending is None after a failed final build). After
    no-progress the once-rule holds as for any failed build: a second one ends "failed" (final-build-failed)."""
    again = after == "no-progress" and any(r.get("type") == "final-build" and r.get("after") == "no-progress"
                                           and r.get("ok") is False for r in _since_done(records.read(m)))
    mig = m.work / "migrated"  # never project_dir: with work/migrated gone that is the user's folder
    snap = endings.project_snapshot(mig) if os.path.isdir(mig) and not files.is_link(mig) else ""
    records.append(m, "final-build", ok=False, after=after, errors=1, why=e.why[:300], snapshot=snap)
    _journal_not_done(m)
    if again:
        finishing(m, "final-build-failed")
        state.end("final")
        return "failed"
    return "back"


def finishing(m: Migration, ending: str) -> None:
    """The `finishing` record (fsynced): step 8 is under way, ending with `ending`. Written once per finish, with the
    run's `blocked-reasons` record (none when the feature list can't be read)."""
    recs = records.read(m)
    if not any(r.get("type") == "finishing" for r in _since_done(recs)):
        records.append(m, "finishing", sync=True, ending=ending)
        try:
            rows = features.load(m.data)["rows"]
        except OSError:
            return
        records.append(m, "blocked-reasons",
                       **features.blocked_reasons(rows, verdicts.this_run(records.read(m, "hmfy.jsonl"), recs)))


def modules(project: Path) -> list[str]:
    """The module folders build-profile.json5 names (`srcPath`), relative to the project; one that leaves it (an
    absolute path, `..`) is left out and never deleted in. Links between are never followed by the delete."""
    try:
        text = (project / "build-profile.json5").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    kept, left = json5.module_folders(text)
    for src in left:
        LOG.warning(f"module folder {src!r} leaves the project: its build output is left alone")
    return kept


def clean(project: Path) -> None:
    """Deletes the generated folders at the project's top and in each module folder, never through a link."""
    for rel in [".", *modules(project)]:
        for name in GENERATED:
            files.remove_tree(project, os.path.normpath(os.path.join(rel, name)))


def build(run: Run, project: Path) -> hvigor.Result:
    """The same build as `hmfy build`, API-21 checks included, for every AI: in the run's unit with
    harmonify's proxy and certificates. Its output goes to a file, never a pipe a server it starts could hold open.
    A build that gave no result (it couldn't start, the build lock stayed busy, a time limit) or whose library fetch
    failed for the network (`offline`) raises FinishError: not the code's fault, so never sent to the AI."""
    from harmonify.system import box

    if not (got := box.available()).ok:  # no sandbox, no build: not the code's fault
        raise FinishError(project, f"harmonify's sandbox ({got.mechanism}) can't start: {got.why}. {got.fix}",
                          build=True)
    try:
        result = _build_here(run, project)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FinishError(project, f"the build couldn't run: {e}", build=True) from None
    if result.errors[:1] == [hvigor.NO_RESULT] or (result.errors[:1] == [hvigor.OHPM_FAILED]
                                                   and offline(''.join(result.errors[1:2]))):
        raise FinishError(project, f"{result.errors[0]} {''.join(result.errors[1:2]).strip()[-300:]}", build=True)
    return result  # any other ohpm failure (a package or version that doesn't exist, a broken oh-package.json5) too


def offline(ohpm_output: str) -> bool:
    """ohpm failed for the network, not the project: one of the signs ohpm 6.1.1 printed when it was tried against
    a refused, reset, silent, unresolvable or unreachable registry or proxy, a TLS failure, or a proxy's 407/5xx.
    A 404 is a package that doesn't exist: the AI's to fix, as is anything unknown."""
    return NETWORK.search(ohpm_output) is not None and NOT_FOUND.search(ohpm_output) is None


def _build_here(run: Run, project: Path) -> hvigor.Result:
    env = network.child_env(system_env.allowed()) | {"HARMONIFY_CONFIG_DIR": str(config.config_path())}
    with tempfile.TemporaryFile() as out:
        p = run.start("final-build", [sys.executable, "-I", "-m", "harmonify.toolchain.hvigor", str(project),
                                      str(run.work.parent)],
                      cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        try:
            code: int | str = p.wait(BUILD_SECONDS)
        except subprocess.TimeoutExpired:
            code = f"no result within {BUILD_SECONDS // 60} min"
        finally:
            run.stop("final-build", grace=10)
        out.seek(0)
        text = out.read().decode("utf-8", "replace")
    return hvigor.result_of(text, text.strip()[-3000:] or f"the build exited {code}")


def _hap(project: Path) -> Path | None:
    """The newest unsigned HAP of the last build, inside the project."""
    root = project.resolve()
    haps = [p.resolve() for p in project.glob("entry/build/**/outputs/**/*-unsigned.hap")
            if files.followable(p) and p.is_file()]
    haps = [p for p in haps if p.is_relative_to(root)]
    return max(haps, key=lambda p: p.stat().st_mtime) if haps else None


def notice(state: State, *keys: str, why: str = "") -> None:
    """Puts step 7's notices `keys` in place of its last ones; `why`: what the phone said about the app."""
    old, state.sent_back = state.sent_back, [t(k, why=why) for k in keys]
    state.change_notices(lambda notices: [x for x in notices if x not in old] + state.sent_back)


def _journal_not_done(m: Migration, why: str = NOT_DONE) -> bool:
    """JOURNAL.md's first line says why the app isn't finished: the agent reads it first. False when it couldn't be
    written."""
    from harmonify.migration.agent_loop import _first_line  # the loop imports this module

    try:
        _first_line(m.work, records.journal(m.work), f"NOT DONE: {why}")
    except OSError as e:  # a full disk: the build's own errors still say it
        LOG.warning(f"JOURNAL.md not changed after the failed final build or install: {e}")
        return False
    return True


def refusal(m: Migration) -> str:
    """Why the newest final install was refused, on one line; "" when it wasn't for what the project says."""
    last = next((r for r in reversed(records.read(m)) if r.get("type") == "final-install"), {})
    said = " ".join(str(last.get("text") or "").split()).removesuffix("AppMod finish")  # hdc's own last line
    return said.rstrip(" .") if last.get("why") == "project" else ""


def _tried_again(recs: list[dict]) -> bool:
    """The one more try after no-progress (or a DONE that won over it) is spent: that build failed or its install was
    refused for what the project says."""
    return any((r.get("after") == "no-progress" or r.get("once")) and
               (r.get("type") == "final-build" and r.get("ok") is False or
                r.get("type") == "final-install" and r.get("why") == "project") for r in recs)


def final_build(run: Run, m: Migration, state: State, phones: Phones, signer: signing.Signer | None, bundle: str,
                after: Literal["done", "no-progress"], once: bool = False, *,
                inspect: Callable[[str], None] | None = None,
                resumed: bool = False) -> Literal["installed", "back", "refused", "failed"]:
    """Step 7, once the loop decides the run is over (`after`): the clean final build (formatted and built again when
    it passes) and the install, each unless done for this snapshot, the code check (`inspect`, never blocking), then
    `finishing`. "back": the build failed and the AI goes on; "refused": the install failed for what the project says
    and the AI goes on; "failed": the build failed again after no-progress or `once` (a DONE that won over a
    no-progress), where a refused install ends the run with its reason, as in a `resumed` one. `resumed`: a killed check is recovered and recorded skipped."""
    if resumed:
        inspection.recover(m)
    project = m.work / "migrated"  # never project_dir: read before the check below, it could be the user's folder
    recs = _since_done(records.read(m))
    if state.steps["final"].status != "now":
        state.begin("final")
    builds = [r for r in recs if r.get("type") == "final-build"]
    # an agent's link, or work/migrated removed by the agent, where the folder at the top may be the user's own:
    # nothing is deleted, hashed, built or read there; a failed build the AI can fix (it can make the project)
    refused = f"{project} is missing" if not os.path.lexists(project) else \
        f"{project} is a link" if files.is_link(project) else ""
    linked, strict = bool(refused), after == "no-progress" or once
    snap = "" if linked else endings.project_snapshot(project)
    hap = None if linked else _hap(project)
    if not (builds and builds[-1].get("ok") is True and builds[-1].get("snapshot") == snap and hap):
        state.activity.set("final_build")
        LOG.info(f"final build of {project} (after {after})")
        plain = ""
        if linked:
            result = hvigor.Result(False, errors=[refused])
        else:
            try:
                clean(project)
            except OSError as e:
                err = _os_error(e, project)
                err.build = err.key != "finish.in_use"  # a folder the project made unreadable: under the once-rule
                raise err from None
            result = build(run, project)
            # only code that builds is formatted, and it is built again formatted; never the customer's own
            # project: its style and its diff stay theirs
            if result.ok and "into" not in layout.open(m.folder)[1]:
                plain = endings.project_snapshot(project)  # the code the AI checked its features on
                done = formatter.checked(project, result, lambda: build(run, project))
                result = done.result
                LOG.info(f"formatted {len(done.files)} ArkTS files; left as they were: {', '.join(done.left) or 'none'}"
                         if done.ran else "the code wasn't formatted: the formatter couldn't run")
            if files.is_link(project) or not os.path.isdir(project):  # build code swapped or removed it
                linked, result = True, hvigor.Result(False, errors=[f"{project} is a link or missing"])
            snap = "" if linked else endings.project_snapshot(project)  # after the build: ohpm's lock file counts
        hap = result.hap.resolve() if result.ok and result.hap else None
        if result.ok and (hap is None or not hap.is_relative_to(project.resolve())):  # hvigorfile code can name any path
            result = hvigor.Result(False, errors=[f"the build named no app package inside {project}"])
        if not result.ok:
            again = strict and _tried_again(recs)
            records.append(m, "final-build", ok=False, after=after, errors=len(result.errors) + len(result.api),
                           snapshot=snap, **({"once": True} if once else {}))
            LOG.warning(f"final build failed: {(result.errors or result.api or ['?'])[0][:300]}")
            _journal_not_done(m)
            notice(state)
            if again:
                finishing(m, "final-build-failed")
                state.end("final")
                return "failed"
            notice(state, "final.back_once" if strict else "final.back")
            state.steps["final"] = Step()
            return "back"
        records.append(m, "final-build", ok=True, after=after, errors=0, snapshot=snap,
                       **({"unformatted": plain} if plain and plain != snap else {}))
    notice(state)  # passed: no "it failed" line stays
    assert hap is not None
    if not any(r.get("type") == "final-install" and r.get("ok") is True and r.get("snapshot") == snap
               for r in _since_done(records.read(m))):
        state.activity.set("final_install")
        out = _install(m, state, phones, signer, bundle, project, hap, snap,
                       {"after": after, **({"once": True} if once else {})})
        if not out.ok:
            told = _journal_not_done(m, REFUSED.format(why=" ".join(out.text.split())[:300].rstrip(".")))
            notice(state)
            # no round follows here when the try is spent or this continue set up no AI, and one the AI isn't told
            # the reason in would only install the same app again
            if not told or resumed or strict and _tried_again(recs):
                raise config.ConfigError.keyed("end.install_failed", serial=phones.hm, why=out.text)
            notice(state, "final.refused_once" if strict else "final.refused", why=refusal(m))
            state.steps["final"] = Step()
            return "refused"
    if resumed:
        inspection.skipped(m, snap, inspection.STOPPED_BEFORE)
    check_installed(m, state, snap, after, None if resumed else inspect)
    return "installed"


def check_installed(m: Migration, state: State, snap: str, after: str, inspect: Callable[[str], None] | None) -> None:
    """Check the recorded installed snapshot and mark the run ready for the final move."""
    if inspect is not None:
        try:
            inspect(snap)
        except (Exception, SystemExit) as e:  # recorded by the pass; Stopped and KeyboardInterrupt stop the run
            if isinstance(e, config.ConfigError) and e.key in backend.PROTECTION_ERRORS:
                raise
            LOG.warning(f"the code check ended with an error, finishing anyway: {e!r}")
    finishing(m, after)
    state.end("final")


def _install(m: Migration, state: State, phones: Phones, signer: signing.Signer | None, bundle: str,
             project: Path, hap: Path, snap: str, ending: dict[str, object]) -> hap_install.Outcome:
    """Signs and installs `hap` on the run's HarmonyOS phone until it is there: a missing phone waits for one, a full
    phone and an app harmonify didn't install (on a phone that isn't a confirmed migration phone) wait for the user, a
    signing problem it can name waits in the signing pause; each then tries again. Returns the install, or its failure
    for what the project says, recorded with the `ending` step 7 was finishing. Any other failure ends the run."""
    event, tries = f"pause:final-{secrets.token_hex(4)}", 0
    while True:
        ready = phones.sign if phones.sign is not None and phones.sign.signer is not None else None
        signer_, choice = (ready.signer, ready.choice) if ready is not None else (signer, None)
        bundle_ = choice.bundle if choice is not None else bundle
        serial = phones.hm
        if not serial:
            phones._wait_for("harmonyos")
            continue
        if signer_ is None:
            raise config.ConfigError.keyed("end.signing_failed", why=messages.Key("signing.no_setup"))
        seen = installs.seen_in(m, "harmonyos", serial)  # the user's yes, for that app only
        out = hap_install.install(hap, root=project.resolve(), signer=signer_, bundle=bundle_, serial=serial,
                                  lock_path=hm_lock(serial), choice=choice, log=LOG.info, migration=m.name,
                                  replace_ok=seen is not None, seen=seen, held_to=baseline.read(m.data))
        records.append(m, "final-install", ok=out.ok, serial=serial, why=out.why, snapshot=snap,
                       **({**ending, "text": out.text[:300]} if out.why == "project" else {}))
        if out.ok:
            with contextlib.suppress(OSError):  # the issue stays open until the next one
                issues.install_over(m, ok=True)
        if out.replaced:  # also when the install failed after the uninstall: the app is gone
            records.append(m, "replace", kind="harmonyos", serial=serial, app=bundle_,
                           **({} if seen is not None else {"auto": True}))
            if seen is None:  # a migration phone's, without asking
                state.say(hap_install.replaced_line(serial, bundle_, out.removed))
        if out.replaced or out.ok and seen is not None:  # the yes is spent, needed or not
            installs.used_up(m, "harmonyos", serial)
        LOG.info(f"final install on {serial}: " + ("installed" if out.ok else f"{out.why}: {out.text[:300]}"))
        if out.ok or out.why == "project":
            return out
        if out.why == "missing" and not any(d.serial == serial and d.ready for d in matching.listed("harmonyos")):
            phones._wait_for("harmonyos")
        elif out.why == "storage":
            params = {"kind": "harmonyos", "serial": serial, "size": f"{max(1, hap.stat().st_size >> 20)} MB"}
            pause.wait(m, "storage", params, lambda: True, [STORAGE_GAPS[min(tries, len(STORAGE_GAPS) - 1)]], state,
                       event=event)
            tries += 1
        elif out.why == "not_ours":  # until the user uninstalls it or allows the replace; then tried again
            phones.replace_pause("harmonyos", serial, bundle_)
        elif out.why == "signing" and out.trouble is not None and phones.sign is not None:
            phones.sign = phones.sign._replace(trouble=out.trouble)
            phones.signing_ready()  # the signing pause until an offer fixes it
        else:
            key = "end.signing_failed" if out.why == "signing" else "end.install_failed"
            raise config.ConfigError.keyed(key, serial=serial, why=out.text)


def scan(m: Migration, project: Path) -> None:
    """The secret scan: the delivered project and JOURNAL.md searched for every value the run's mask holds, the
    findings recorded (never the value) and fsynced before the copies and the secrets are deleted, so status, the
    end screen and the report read them afterwards. A repeated step 8 keeps the first record: the secrets may be
    gone by then."""
    if any(r.get("type") == "secret-scan" for r in _since_done(records.read(m))):
        return
    mask = masking.active()
    s = masking.scan(project, [m.work / "JOURNAL.md"], mask, GENERATED)
    records.append(m, "secret-scan", sync=True, found=[f._asdict() for f in s.found], generated=s.generated,
                   build_folders=s.build_folders[:20], unread=len(s.unread), unread_first=s.unread[0][0] if s.unread else "",
                   unread_first_extra=bool(s.unread and s.unread[0][1]),
                   checked=sum(1 for k in mask.known if not k.what.endswith("_basic")))  # a pair's header isn't a value
    LOG.info(f"secret scan: {len(s.found)} found, {s.generated} in build output, {len(s.unread)} unreadable")


class Scanned(NamedTuple):
    found: list[tuple[str, int, str, bool]]  # file (JOURNAL.md's full path), line, what it is, in JOURNAL.md
    generated: int  # findings in build output: counted, not listed
    build_folders: list[str]  # where they are, relative to the project
    checked: int  # the values searched for
    unread: int  # files and folders that couldn't be read
    unread_first: str  # JOURNAL.md's full path


def scanned(m: Migration, lang: str | None = None) -> Scanned | None:
    """The newest secret-scan record, its findings named in `lang` (the user's when None); None before step 8 ran it."""
    rec = next((r for r in reversed(records.read(m)) if r.get("type") == "secret-scan"), None)
    if rec is None:
        return None
    lang = lang or messages.language()

    def what(key: object, params: object) -> str:
        try:  # a record of another version: the key as it is
            return messages.render(lang, str(key), **(params if isinstance(params, dict) else {}))
        except (KeyError, IndexError, ValueError):
            return str(key)

    found = [(str(m.work / str(f.get("file"))) if f.get("extra") is True else str(f.get("file")),
              int(f["line"]) if isinstance(f.get("line"), int) else 0, what(f.get("what"), f.get("params")),
              f.get("extra") is True) for f in rec.get("found") or [] if isinstance(f, dict)]
    generated, checked, unread = (v if isinstance(v := rec.get(k), int) else 0 for k in ("generated", "checked", "unread"))
    folders = [str(f) for f in rec.get("build_folders") or [] if isinstance(f, str)]
    first = str(rec.get("unread_first") or "")
    return Scanned(found, generated, folders, checked, unread,
                   str(m.work / first) if rec.get("unread_first_extra") is True else first)


def finish(m: Migration) -> Path:
    """Step 8, each part skipped when already done: work/migrated renamed to the top (never over an existing folder)
    or, after a fix run, the project at the top updated file by file; the secret scan; the copies deleted; the
    `finish` record; the user's signing config; the sweep of signing files no migration uses. Raises FinishError."""
    mig, top = m.work / "migrated", target(m)
    finished = any(r.get("type") == "finish" for r in _since_done(records.read(m)))
    try:
        if finished and in_place.base(m) is not None:  # a fix's step 8 stopped in its cleanup: the project was
            in_place.done(m)  # updated already; a second update would take a half-deleted copy for the AI's deletions
        elif os.path.lexists(mig):
            if files.is_link(mig):
                raise FinishError(mig, "it is a link", "finish.failed")
            if in_place.base(m) is not None and top.is_dir() and not files.is_link(top):
                from harmonify.migration import own_project  # not at import: it imports this module

                clean(mig)
                own_project.keep_fixed(m, top)
                in_place.update(m, top)  # a fix run: the files inside, never the folder the customer has open
            else:
                if os.path.lexists(top):  # a folder of the user's
                    raise FinishError(top, "already exists", "finish.target_exists")
                clean(mig)
                work = files.open_root(m.work)  # through the pinned harmonify-data/, never a folder put there
                if isinstance(work, int):  # POSIX. An agent's chmod: a folder moved to another parent needs write permission
                    try:  # opened never through a link, then changed on that descriptor: no swap between check and chmod
                        fd = os.open("migrated", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=work)
                    finally:
                        os.close(work)
                    try:
                        os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | stat.S_IWUSR | stat.S_IXUSR)
                    finally:
                        os.close(fd)
                files.rename_beneath(m.work, "migrated", m.folder, top.name)  # inside the migration folder: one volume
                files.fsync_dir(m.folder)
        elif _ours(m, since := _since_done(records.read(m))) or top.is_dir() and any(
                r.get("type") == "finish" and PureWindowsPath(str(r.get("project", ""))).name == top.name
                for r in since):
            # what the last final build built, or what this run's own `finish` record names: that one may have
            # changed since (the signing config goes in last)
            clean(top)
        else:  # nothing moved: the folder at the top, if any, is the user's
            raise FinishError(mig, "missing", "finish.failed")
        scan(m, top)  # before the copies and the secrets go
        # the copies with the key files go at done, and the Git history with the agent's .git a build set aside
        for copy in ("original", "build-copy", "android-build", "git", "agent-git", "git-build"):  # scaffold's
            files.remove_tree(m.data, copy)
        if not finished:
            records.append(m, "finish", sync=True, project=str(top))
            if not any(r.get("type") == "finish" for r in _since_done(records.read(m))):  # append never raises
                raise OSError(errno.ENOSPC, "the finish record couldn't be written", str(m.records))
        in_place.done(m)  # after the record: a stop before it runs the update again, which finds it done
    except OSError as e:
        raise _os_error(e, top) from None
    with contextlib.suppress(OSError, config.ConfigError):  # the project is delivered either way
        from harmonify.migration import own_project  # not at import: it imports this module

        own_project.give_back(m, top)
    project_signing.write(m, top)  # last: after the AI's last session and the scan, before the sweep reads the list
    try:
        signing.sweep_retired()  # the signing files only finished migrations used go
    except (SystemExit, OSError) as e:  # the signing lock busy: the next sweep deletes them
        LOG.warning(f"retired signing files not swept: {e}")
    LOG.info(f"the project is in {top}")
    return top
