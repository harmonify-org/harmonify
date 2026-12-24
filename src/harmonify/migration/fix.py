"""The automatic fix, asked for through `harmonify chat <NAME>`: one more run on a finished or stopped migration
that works only on the feature rows still open. Its `fix` record is written first under the run lock, so a stopped
fix run continues as one. A finished migration no longer has its original app: `restore_original` copies the
recorded project back to original/ so the run builds it again; when that project is gone or changed, the run compares
with the source code."""

from __future__ import annotations

import os
from pathlib import Path

from harmonify import config
from harmonify.migration import features, finish, in_place, layout, log, project_signing, records
from harmonify.migration.layout import Migration
from harmonify.system import files

REOPENED = ("tool", "phone", "failure", "other")  # blocked categories harmonify or the AI can get past
ASKED = "account"  # reopened only when the run has a test account: behind a login, or written before kinds
KEY = "account: key"  # waits for a key or an ID only the user has, which no fix takes yet
SETUP = "agc"  # reopened only when the user says it is set up in AppGallery Connect now
LEFT = (ASKED, KEY, "real", SETUP, "backend", "release")  # left as they were (`skipped`) when a fix doesn't reopen them
DONE = ("works", "platform")
NOT_DONE = ("this is a fix run: finish the feature rows still open (hmfy features) and leave the rows that work as "
            "they are; then harmonify names here the rows to check again")
CHECK_AGAIN = "check these rows that worked before this run again"
# original/ while it is copied back, and the recorded zip unpacked again: in records/, which no agent reads
COPY = "records/original-fix"
UNZIP = "records/original-fix-zip"
NO_PROJECT = "fix_no_project"  # the source-only reasons: the recorded project is gone,
CHANGED = "fix_project_changed"  # or changed since the migration started (its fingerprint differs)
LOG = log.logger("fix")


def active(m: Migration) -> dict | None:
    """The fix record of the run going on, None when no fix is on."""
    return next((r for r in reversed(finish._since_done(records.read(m))) if r.get("type") == "fix"), None)


def last(m: Migration) -> dict | None:
    """The newest fix record, on or finished (the report's)."""
    return next((r for r in reversed(records.read(m)) if r.get("type") == "fix"), None)


def this_run(recs: list[dict]) -> list[dict]:
    """The records from the newest fix's start on, all of them without one: what a check that looks once per
    migration (the secret scan, the clear-data offer) reads, so a fix run gets its own."""
    starts = [i for i, r in enumerate(recs) if r.get("type") == "fix"]
    return recs[starts[-1]:] if starts else recs


def interactive(m: Migration) -> bool:
    """The fix on is the interactive mode's: the customer asks for each step, on their screen."""
    return (rec := active(m)) is not None and rec.get("interactive") is True


def since(m: Migration) -> int:
    """The round the fix on started after, 0 without one."""
    rec = active(m)
    return int(rec.get("round", 0)) if rec else 0


def _category(row: dict) -> str:
    try:
        category = features.blocked_category(str(row.get("reason", "")))[0]
    except ValueError:
        return "other"
    return KEY if category == ASKED and features.account_kind(row) == "key" else category


def account_rows(data: dict) -> list[dict]:
    """The rows blocked behind a login (and those written before kinds): a test account can open them."""
    return [r for r in data["rows"] if r["state"] == "blocked" and _category(r) == ASKED]


def setup_rows(data: dict) -> list[dict]:
    """The rows blocked until something is set up in AppGallery Connect: only the user knows whether it is."""
    return [r for r in data["rows"] if r["state"] == "blocked" and _category(r) == SETUP]


def release_rows(data: dict) -> list[dict]:
    """The rows only a release build can check, which harmonify doesn't make."""
    return [r for r in data["rows"] if r["state"] == "blocked" and _category(r) == "release"]


def _scope(account: bool, setup: bool) -> tuple[str, ...]:
    """The blocked categories a fix reopens: those it can get past, and those the user's answers unblock."""
    return REOPENED + ((ASKED,) if account else ()) + ((SETUP,) if setup else ())


def anything(data: dict, account: bool = True, setup: bool = True) -> bool:
    """Whether a fix has rows to work on: open, or blocked for a reason it can get past or its questions unblock
    (`account`, `setup`: their answers, counted as yes until they are asked)."""
    scope = _scope(account, setup)
    return bool(features.open_ids(data)) or any(
        r["state"] == "blocked" and _category(r) in scope for r in data["rows"])


def _recheck(data: dict) -> list[str]:
    """The working rows checked again at the end: each main feature's working rows, every working list row when the
    list has no main features."""
    rows = [r for r in data["rows"] if r["state"] == "works" and r.get("origin") in features.SCORED]
    main = [r for r in rows if r.get("main", "detail") != "detail"]
    return [r["id"] for r in main or rows]


def kept_out(m: Migration) -> list[str]:
    """The files in the finished project at the top that the AI may not see in its copy, the folders a
    copy leaves out included (.idea, .gradle, .git, oh_modules): key stores, .env, service settings unless allowed
    (android.withhold), and settings files holding a value the mask would take (never the AI's own <withheld>
    placeholders or short values). The customer's folder, so the copy refuses while any is there."""
    from harmonify.android import withhold

    if (top := finish.project_dir(m)) == m.work / "migrated":
        return []
    answers = layout.open(m.folder)[1].get("answers")
    allow = isinstance(answers, dict) and answers.get("service_configs") == "allowed"
    found = withhold.scan(top, allow_service=allow, whole=True)
    names = {rel.rpartition("/")[2].lower() for rel, _ in withhold._walk(top, whole=True)}
    secret = [path for path, _ in found.replaced
              if (data := withhold._read(top / path)) is None or withhold.masked(path, data, names)]
    from harmonify.migration import own_project  # not at import: the loop imports this module

    record = layout.open(m.folder)[1]
    into = own_project.into(record)  # put back by hand: what the current profile names, and what the start
    left = into.get("withheld") if into else None  # kept out (a renamed bundle's profile names none any more)
    own = [] if into is None else own_project.signing_files(top) + [
        str(p) for p in (left if isinstance(left, list) else []) if os.path.lexists(top / str(p))]
    return list(dict.fromkeys([f.path for f in found.files] + own)) + secret + _links_out(top, allow)


def _links_out(top: Path, allow: bool) -> list[str]:
    """The links in `top` the copy would carry to the AI, never followed: one whose own name is withheld
    (release.jks -> .gradle/signing-data), and one that leads outside the folder (a key store kept elsewhere), which
    the start's copy dropped (scaffold.drop_outside_links)."""
    from harmonify.android import withhold
    from harmonify.migration import scaffold

    real, out = os.path.realpath(top), []
    for folder, dirs, names in os.walk(top):
        for n in sorted(dirs + names):
            p = os.path.join(folder, n)
            if not withhold._linked(p):
                continue
            rel = Path(p).relative_to(top).as_posix()
            try:
                outside = not scaffold._inside(real, os.path.realpath(p))
            except OSError:  # Windows: a link past the drive's top
                outside = True
            if outside or withhold.by_name(rel, allow)[1] is not None:
                out.append(rel)
        dirs[:] = [d for d in dirs if not withhold._linked(os.path.join(folder, d))]
    return out


def _kept_out_error(m: Migration, hidden: list[str]) -> config.ConfigError:
    more = f" (+{len(hidden) - 10})" if len(hidden) > 10 else ""
    return config.ConfigError.keyed("migrate.fix_kept_out", path=finish.project_dir(m),
                                    files=", ".join(hidden[:10]) + more)


def original_app(m: Migration) -> bool:
    """The original app is saved for the run to install: its APK, or an iOS app's built .app."""
    from harmonify.android import build

    return (m.records / build.ORIGINAL_APK).is_file() or (m.records / build.ORIGINAL_APP).is_dir()


def needs_original(m: Migration) -> bool:
    """A fix's run needs original/ back to build it: harmonify built the original app and deleted it at done, or an
    earlier fix couldn't build it (its project gone or changed), and no saved copy is left."""
    ab = layout.open(m.folder)[1].get("android_build")
    return not original_app(m) and isinstance(ab, dict) and (
        ab.get("outcome") == "built" or ab.get("why") in (NO_PROJECT, CHANGED))


def restore_original(m: Migration, project: Path, *, move: bool = False) -> bool:
    """`project` back as original/, as the migration's start made it: copied (`move`: renamed, a zip unpacked again
    for this), its Git history cloned again, outside links dropped, read-only. False, with nothing changed, when it
    isn't the project the migration started from (the AI reads source/ as it was then): its fingerprint differs and
    its recorded file hashes, when there are any, don't all match (a fingerprint made on Windows folds names' case).
    OSError, scaffold's no-space error or ConfigError when the copy fails; the half copy is left for the next try to
    delete."""
    from harmonify.android.project import fingerprint
    from harmonify.migration import git_history, rules, scaffold

    for name in (COPY, "git"):  # a stopped try's
        if os.path.lexists(m.data / name):
            files.remove_tree(m.data, name)
    if move:
        files.replace(project, m.data / COPY)
    else:
        scaffold._copy(project, m.data / COPY)
    fp, hashes = fingerprint(m.data / COPY)
    if fp != layout.open(m.folder)[1].get("fingerprint") and (
            (old := rules.source_files(m)) is None or rules.changed_files(old, hashes)):
        files.remove_tree(m.data, COPY)
        return False
    if not move and (why := git_history.clone_history(project, m.history)):  # a zip holds no repository
        LOG.warning(why)
    scaffold.drop_outside_links(m.data / COPY)
    files.replace(m.data / COPY, m.original)  # moved writable: a read-only folder can't change its parent (macOS)
    scaffold.read_only(m.original)
    return True


def start(m: Migration, account: bool, interactive: bool = False, setup: bool = False) -> int:
    """A fix's start, under the run lock, each part done once however often it runs: the fix record first (checked to
    have landed), then a finished project copied where the agent works on it (without harmonify's or the customer's
    signing settings; the project itself stays at the top), the blocked rows in scope reopened (`account`, `setup`:
    the user's answers; never those waiting for a key) and JOURNAL.md's first line. Returns how many rows are open.
    OSError when the record can't be written, finish.FinishError when the project can't be copied. `interactive`:
    nothing is reopened or rechecked."""
    if (rec := active(m)) is None:
        data = features.load(m.data)
        scope = () if interactive else _scope(account, setup)
        records.append(m, "fix", sync=True, round=records.last_round(m),
                       before={r["id"]: r["state"] for r in data["rows"]},
                       reopened=[r["id"] for r in data["rows"] if r["state"] == "blocked" and _category(r) in scope],
                       skipped=[] if interactive else [r["id"] for r in data["rows"] if r["state"] == "blocked"
                                                       and _category(r) in LEFT and _category(r) not in scope],
                       recheck=[] if interactive else _recheck(data), **({"interactive": True} if interactive else {}))
        if (rec := active(m)) is None:  # records.append never raises: a full disk shows here
            raise OSError("the fix run's record couldn't be written")
        if not interactive:
            from harmonify.migration.agent_loop import _first_line  # the loop imports this module

            _first_line(m.work, records.journal(m.work), f"NOT DONE: {NOT_DONE}")
    from harmonify.migration import own_project  # not at import: the loop imports this module

    if (top := finish.project_dir(m)) != m.work / "migrated":  # the finish moved it: never work in the user's folder
        if hidden := kept_out(m):  # every copy, a retried one too: files added since the start checked
            raise _kept_out_error(m, hidden)
        project_signing.refuse_unreadable(m, top)
        own_project.take_out(m, top, write=False)
        try:  # a copy: the project stays where the customer may have it open
            in_place.copy_in(m, top)
        except OSError as e:
            raise finish._os_error(e, top) from None
    try:
        own_project.take_out(m, m.work / "migrated")
        project_signing.drop(m, m.work / "migrated")  # harmonify's signing config never goes to the AI
    except OSError as e:
        raise finish._os_error(e, m.work / "migrated") from None
    after = int(rec.get("round", 0))
    reopen = set(rec.get("reopened") or [])
    with features.edit(m.data) as data:
        for r in data["rows"]:  # once each: a stop before this edit left them blocked
            if r["id"] in reopen and r["state"] == "blocked" and not any(
                    isinstance(h, dict) and h.get("reopened") == "blocked" and h.get("fix") == after
                    for h in r["history"]):
                r["history"].append({"t": features._now(), "round": after, "reopened": "blocked", "fix": after})
                r["state"], r["reason"] = "open", ""
        return len(features.open_ids(data))


def rechecked_row(row: dict, after: int) -> bool:
    return any(int(v.get("round", 0)) > after for v in row["verdicts"])


def rechecked(m: Migration) -> set[str]:
    """The rows the fix on checks again that have a result since it started (none without a fix)."""
    if (rec := active(m)) is None:
        return set()
    try:
        by_id = {r["id"]: r for r in features.load(m.data)["rows"]}
    except (SystemExit, OSError):
        return set()
    after = int(rec.get("round", 0))
    return {i for i in rec.get("recheck") or [] if (r := by_id.get(i)) is not None and rechecked_row(r, after)}


def blocker(m: Migration, data: dict) -> str:
    """Why a fix run can't end yet once every row is closed: the working rows it checks again that have no result
    since the fix started, said for the phones the run has. "" when none is left, or no fix is on."""
    if (rec := active(m)) is None:
        return ""
    after = int(rec.get("round", 0))
    by_id = {r["id"]: r for r in data["rows"]}
    left = [i for i in rec.get("recheck") or [] if (r := by_id.get(i)) is not None and not rechecked_row(r, after)]
    if not left:
        return ""
    where = "on both phones" if original_app(m) else "on the HarmonyOS phone, against the source code"
    return (f"{CHECK_AGAIN} {where} and give each its result again: " + ", ".join(left[:20])
            + (f" and {len(left) - 20} more" if len(left) > 20 else ""))


def goal(m: Migration) -> bytes:
    """GOAL.md's part for a fix on, b"" without one; its checks name the phones the run has."""
    if (rec := active(m)) is None:
        return b""
    from harmonify.migration.agent_loop import PKG

    if rec.get("interactive") is True:
        return (PKG / "agent/goal-issue.md").read_bytes()

    where = ("on both phones" if original_app(m) else
             "on the HarmonyOS phone, against the source code (the original app isn't installed in this run)")
    return (PKG / "agent/goal-fix.md").read_text(encoding="utf-8").replace("{recheck_where}", where).encode("utf-8")


def report(m: Migration) -> dict[str, list[dict]] | None:
    """The newest fix run's four lists of rows: closed, still open, skipped when asked, and done rows whose result
    changed (rows the AI added during it go by their state). None when the migration never had one, or its newest
    was the interactive mode's (the report's Follow-up section says what that did)."""
    if (rec := last(m)) is None or rec.get("interactive") is True:
        return None
    before = rec.get("before") if isinstance(rec.get("before"), dict) else {}
    skipped = set(rec.get("skipped") or [])
    out: dict[str, list[dict]] = {"closed": [], "open": [], "skipped": [], "changed": []}
    for r in features.load(m.data)["rows"]:
        was = before.get(r["id"])
        if r["id"] in skipped:
            out["skipped"].append(r)
        elif was in DONE:
            if r["state"] != was:
                out["changed"].append(r)
        elif r["state"] == "dropped" and was in (None, "dropped"):  # dropped before, or a duplicate the AI added
            continue
        else:
            out["closed" if r["state"] in DONE or r["state"] == "dropped" else "open"].append(r)
    return out


def refused(m: Migration, interactive: bool = False) -> config.ConfigError | None:
    """Why a fix can't start on `m`: no feature list, nothing to work on, a finish half done (it goes on first), or
    files the AI may not see in the finished project. None when it can. `interactive`: the interactive mode, which
    also opens with nothing left open (the customer's own problems), and never beside the other kind of fix."""
    data = features.load(m.data)
    if not data["rows"]:
        return config.ConfigError.keyed("migrate.fix_no_list", name=m.name)
    if (rec := active(m)) is not None:
        other = (rec.get("interactive") is True) != interactive
        return config.ConfigError.keyed("migrate.fix_other_on" if interactive else "migrate.fix_interactive_on",
                                        name=m.name) if other else None
    if finish.pending(m) is not None:
        return config.ConfigError.keyed("migrate.fix_finish_first", name=m.name)
    if not interactive and not anything(data):
        return config.ConfigError.keyed("migrate.fix_finish_first" if finish.refusal(m) else "migrate.fix_nothing",
                                        name=m.name)
    if hidden := kept_out(m):  # said before any question; fix.start checks again right before the copy
        return _kept_out_error(m, hidden)
    return None
