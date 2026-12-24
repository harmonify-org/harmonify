"""What `list`, `status` and bare `harmonify` print about migrations: the table, one migration in detail, the WHEN
words, the continue command and the pick list. Only reads (the index may save what its read healed)."""

from __future__ import annotations

import contextlib
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from harmonify import config, terminal
from harmonify.messages import t
from harmonify.ai import backend as ai
from harmonify.migration import activity, estimate, finish, index, layout, pause, records, rules, stream
from harmonify.migration.layout import Migration
from harmonify.migration.index import Entry, View
from harmonify.system import host
from harmonify.terminal import blocks

WHY = ("cap", "usage-limit", "round-failed", "no-change", "stopped", "error", "interrupted", "not-started",
       "crash-loop", "logged-out", "plan-limit", "key-refused", "credit", "model-unavailable",
       "disk-full", "codex-check", "codex-config", "finish-failed")
# stopped on something only the user can fix
NEEDS_YOU = ("logged-out", "plan-limit", "crash-loop", "key-refused", "credit", "model-unavailable", "codex-check",
             "codex-config")


def continue_command(folder: Path | None = None) -> str:
    """The command that continues the migration in `folder`, as it can be pasted into the user's shell: its
    name, quoted for it (host.shell_quote: POSIX shells, and on Windows cmd.exe and PowerShell); the full path ANSI-C
    quoted ($'…', bytes as \\xNN) when the name isn't UTF-8 or holds a control or format character (shown as it is,
    it would drive the terminal), which bash and zsh read back exactly. None: with a <folder> to fill in (a missing
    migration, continued from its new place)."""
    if folder is None:
        return "harmonify migrate <folder>"
    if terminal.printable(folder.name) == folder.name:  # printable escapes surrogates (bytes that aren't UTF-8) too
        return f"harmonify migrate {host.shell_quote(folder.name)}"
    # shortcut: on Windows a name gets here when it isn't UTF-8 (a lone surrogate), or holds a format character
    # (U+202E) and its caller doesn't refuse it first (list's needs-you line does not); cmd.exe and PowerShell can't
    # read this form: bash's stays until a Windows user meets one
    quoted = "".join(chr(b) if 0x20 <= b < 0x7F and b not in b"\\'" else "\\" + chr(b) if b in b"\\'"
                     else f"\\x{b:02x}" for b in os.fsencode(folder))
    return f"harmonify migrate $'{quoted}'"


def continue_anywhere(folder: Path) -> dict[str, str]:
    """continue_command for a text read later, in any shell, as the report shows a run's end: {"command": ...}
    when cmd.exe, PowerShell and Git Bash read one alike, else one for each ("powershell", "cmd", "posix"); bash's
    $'...' form as it is."""
    command = continue_command(folder)
    if command.startswith("harmonify migrate $'"):
        return {"command": command}
    forms = host.shell_forms([folder.name], ("powershell", "cmd", "posix"))
    return {shell or "command": f"harmonify migrate {line}" for shell, line in forms.items()}


def gb(n: object) -> str:
    """Bytes as GB with one decimal, rounded down (free space is never overstated); "?" when it isn't a number."""
    return f"{n // 10**8 / 10:.1f}" if isinstance(n, int) and not isinstance(n, bool) else "?"


def home_short(path: object) -> str:
    """A path under the home folder as ~/…, as the user typed it at the start."""
    p = Path(str(path))
    try:
        return "~/" + p.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(p)


def disk_params(end: dict) -> dict[str, str]:
    """A disk-full end's {path} and {free} as its texts show them."""
    return {"path": home_short(end.get("path", "?")), "free": gb(end.get("free"))}


def start_command() -> str:
    """The command that starts a new migration."""
    return t("list.start_command")


def _local(d: datetime) -> datetime:
    return d.astimezone()  # the computer's time zone


def _created(e: Entry) -> datetime | None:
    return index._time({"t": e.created})  # the records' own reader: an unreadable or out-of-range time is None


def ago(d: datetime, now: datetime | None = None) -> str:
    """'just now', '5 min ago', '3 h ago', 'yesterday', 'Oct 19' within the year, else 2025-10-19. Month names come
    from the catalogue, never the OS locale: a LC_TIME other than the chosen language mustn't mix languages."""
    now = _local(now or datetime.now(timezone.utc))
    d = _local(d)
    s = (now - d).total_seconds()
    if s < 60:  # a clock a little ahead too
        return t("when.now")
    if s < 3600:
        return t("when.min", n=int(s // 60))
    if s < 86400:
        return t("when.hours", n=int(s // 3600))
    if (now.date() - d.date()).days == 1:
        return t("when.yesterday")
    if d.year == now.year:
        return t("when.date", month=t(f"when.month.{d.month}"), day=d.day)
    return f"{d:%Y-%m-%d}"


def duration(seconds: float) -> str:
    n = int(seconds // 60)
    return t("time.min", n=n) if n < 60 else t("time.hours", h=n // 60, m=n % 60)


def took(seconds: float | None) -> str:
    """A time as the whole screen says it ("18 s", "2 min", "1 h 12 min"); "" when not known."""
    return "" if seconds is None else t("working.seconds", n=int(seconds)) if seconds < 60 else duration(seconds)


def _cause(r: ai.Retry | None) -> str:
    """The error a retry names, as the line says it: up to its first ":", ";", "(" or address, at most 40 characters
    (its whole text is behind `?`)."""
    text = re.split(r"[:;(]|https?://", r.cause)[0].strip() if r is not None else ""
    return text if len(text) <= 40 else text[:39].rstrip() + "…"


def ai_now(s: stream.Status, word: str) -> list[str]:
    """The status line's words for what an AI session does: its head, then its details (`word`: the open tool
    use's, screen.ai.*). A time not known is left out; none after the session's result."""
    r = s.retry
    match s.kind:
        case "waiting":
            parts = [t("screen.ai.waiting"), took(s.since)]
        case "thinking":
            parts = [t("screen.ai.thinking"), took(s.since)]
        case "answering":
            parts = [t("screen.ai.working")]
        case "tool":
            parts = [t(f"screen.ai.{word}"), took(s.since)]
        case "background":
            parts = [t("screen.ai.working"), t("screen.ai.background", n=s.background), took(s.since)]
        case "compacting":
            parts = [t("screen.ai.compacting"), t("screen.ai.compacting_why")]
        case "compacted":
            parts = [t("screen.ai.compacted"), took(s.took)]
        case "rate_limit" if r is not None and r.attempt and r.limit:
            parts = [t("screen.ai.rate_limit", n=r.attempt, limit=r.limit)]
        case "rate_limit":
            parts = [t("screen.ai.rate_limit_plain")]
        case "retrying" if r is not None and r.attempt and r.limit:
            parts = [t("screen.ai.retrying", n=r.attempt, limit=r.limit), _cause(r)]
        case "retrying":
            parts = [t("screen.ai.retrying_plain"), _cause(r)]
        case "done":
            parts = []
        case _:  # starting, network: the sentence alone
            parts = [t(f"screen.ai.{s.kind}")]
    return [p for p in parts if p]


def left_text(left: estimate.Left | None) -> str:
    """The time left as the live screen and status say it, rounded to what the estimate can hold: 10 minutes under
    an hour, half hours under 3 hours, then whole hours."""
    if left is None:
        return t("left.unknown")
    n = left.seconds / 60
    if n < 15:
        return t("left.soon")
    said = t("time.min", n=round(n / 10) * 10) if n < 55 else \
        t("time.h", h=f"{round(n / 30) / 2:g}" if n < 165 else str(round(n / 60)))
    return t("left.rough" if left.rough else "left.about", time=said)


def _run_since(v: View) -> datetime | None:
    """When the run holding the lock started; None when the last run-start already has its run-end: then the lock is
    held by something else (a report rebuild, the scaffold's install, or a run about to record its start)."""
    starts = [i for i, r in enumerate(v.runs) if r.get("type") == "run-start"]
    if not starts or any(r.get("type") == "run-end" for r in v.runs[starts[-1]:]):
        return None
    return v.since


def when(v: View, now: datetime | None = None) -> str:
    if v.state in ("running", "waiting", "answer"):
        since = _run_since(v)
        return t("when.started", when=ago(since, now)) if since else ""
    d = v.since if v.state in ("stopped", "done") and v.since else _created(v.entry)
    return ago(d, now) if d else ""


def _word(v: View) -> str:
    if v.state == "done" and v.detail in ("no-progress", "final-build-failed"):
        return t("state.done_no_progress" if v.detail == "no-progress" else "state.done_build_failed")
    return t(f"state.{v.state}")


MARK: dict[str, tuple[str, terminal.Colour]] = {  # each state's mark and colour; the words are state.*
    "running": ("●", "cyan"), "waiting": ("‖", "yellow"), "answer": ("!", "yellow"), "stopped": ("‖", "yellow"),
    "done": ("✓", "green"), "missing": ("✗", "red"), "unavailable": ("✗", "red"), "duplicate": ("!", "yellow"),
    "newer": ("!", "yellow")}


def _needs_you(v: View) -> bool:
    """Stopped on something only the user can fix (logged out, plan limit, crash loop), or waiting for the user's
    answer in its migrate window."""
    return (v.state == "stopped" and v.detail in NEEDS_YOU) or v.state == "answer"


def watch_tv_or_car(m: Migration, entry: Entry) -> bool:
    """An older harmonify's Android migration of a watch, TV or car app, read from its copy of the project: it never
    continues. A Mac app's iOS migration isn't looked for: Xcode's read would add seconds to every look."""
    from harmonify.android import project as android  # not at import, as build in detail
    from harmonify.migration import source_platform

    try:
        if (source_platform.recorded(m) or "android") != "android" or not entry.module or not m.original.is_dir():
            return False
        variants = android.read(m.original).variants
    except (Exception, config.ConfigError):  # its copy can't be read (gone, refused, files the reader can't take)
        return False  # not known to be one
    return any((v.module, v.name) == (entry.module, entry.variant) and v.offer == android.GREY for v in variants)


def unsupported(name: str) -> str:
    """What to do with a watch, TV, car or Mac app's migration instead of continuing it."""
    return t("migrate.unsupported_unfinished", name=name, remove=remove_command(name))


def remove_command(name: str) -> str:
    return f"harmonify remove {host.shell_quote(name)}"


def _rename(v: View) -> bool:
    """Its folder is there under a name harmonify refuses (layout.bad_name): renaming it is the only way on."""
    return v.state not in rules.BLOCKING and v.twin is None and layout.bad_name(v.entry.folder)


def mark(v: View, needs: bool = False) -> tuple[str, terminal.Colour]:
    """The state as a mark and its word ("‖ stopped"), and its colour; with `needs` (list) one only the user can move
    on is a red "! needs you", and one to rename first a yellow "! rename folder"."""
    if needs and _rename(v):
        return "! " + t("state.rename"), "yellow"
    if needs and _needs_you(v):
        return "! " + t("state.needs_you"), "red"
    sign, colour = MARK.get(v.state, ("!", "yellow"))
    if v.state == "done" and v.detail == "no-progress":
        sign, colour = "!", "yellow"
    elif v.state == "done" and v.detail == "final-build-failed":
        sign, colour = "✗", "red"
    return f"{sign} {_word(v)}", colour


def _pad(s: str, width: int) -> str:
    return s + " " * (width - terminal._width(s))


def table(views: list[View], now: datetime | None = None) -> list[str]:
    """The grey header and one row per migration, aligned by display width (CJK counts 2); the states with their
    marks, coloured in a terminal."""
    marks = [mark(v, needs=True) for v in views]
    rows = [(terminal.printable(v.entry.name), terminal.printable(v.entry.app), state, when(v, now))  # app: the
            for v, (state, _) in zip(views, marks)]  # project's own label, which a build.gradle string can give ESC
    head = tuple(t(f"list.head.{k}") for k in ("name", "app", "state", "when"))
    widths = [max(terminal._width(r[i]) for r in [head, *rows]) for i in range(3)]
    lines = [terminal.paint("   ".join([*(_pad(head[i], widths[i]) for i in range(3)), head[3]]).rstrip(), "grey")]
    for (name, app, state, w), (_, colour) in zip(rows, marks):
        coloured = terminal.paint(state, colour) + " " * (widths[2] - terminal._width(state))  # outside the codes
        lines.append("   ".join([_pad(name, widths[0]), _pad(app, widths[1]), coloured, w]).rstrip())
    return lines


def hint(v: View) -> str | None:
    """The line after the table for a migration that needs attention, with how to remove it where that helps; None
    for the others."""
    name, folder = v.entry.name, v.entry.folder
    if v.twin is not None:  # duplicate, and running with a copy
        return t("hint.duplicate", name=name, path=folder, other=v.twin) + "\n  " + t("hint.remove_one")
    if v.state == "missing":
        return (t("hint.missing", name=name, path=folder, command=continue_command()) + "\n  "
                + t("hint.forget", name=name))
    if v.state == "unavailable":  # until it comes back or is forgotten: a renamed parent folder too
        return t("hint.unavailable", name=name, path=folder) + "\n  " + t("hint.forget", name=name)
    if v.state == "newer":
        return t("hint.newer", name=name, version=v.detail)
    if _rename(v):  # listed, so what it uses is kept; not continued or installed until it is renamed
        return t("layout.bad_name", path=folder)
    return None


def _name(v: View) -> str:
    return continue_command(v.entry.folder).removeprefix("harmonify migrate ")


def needs_you(views: list[View]) -> list[str]:
    """The line under its red "!" for the migrations only the user can move on (_needs_you), wrapped to the window;
    [] for none."""
    names = [_name(v) for v in views if _needs_you(v)]
    if not names:
        return []
    command = f"harmonify status {names[0]}"
    text = t("list.needs_you_one", name=names[0]) if len(names) == 1 else \
        t("list.needs_you_many", n=len(names), names=", ".join(names))
    rows = blocks._hang("! ", text, blocks.columns(), [command] if len(names) == 1 else ())
    return [terminal.paint("!", "red") + rows[0][1:], *rows[1:]]


def rename_note(views: list[View]) -> list[str]:
    """The lines under their yellow "!" for the rows list marks "rename folder": why, what to do and where they are,
    said once for all of them and wrapped to the window; [] for none."""
    folders = [v.entry.folder for v in views if _rename(v)]
    if not folders:
        return []
    where = ", ".join(dict.fromkeys(terminal.short_path(f.parent) for f in folders))
    text = t("list.rename_one", where=where) if len(folders) == 1 else t("list.rename_many", n=len(folders), where=where)
    rows = blocks._hang("! ", text, blocks.columns())
    return [terminal.paint("!", "yellow") + rows[0][1:], *rows[1:]]


def listing(views: list[View], now: datetime | None = None) -> list[str]:
    """`list`'s output: the table, then a blank line and the hints, if any, then the rename note and the needs-you
    line, wrapped to the window."""
    if not views:
        return [t("list.none", command=start_command())]
    hints, pairs = [], set()
    for v in views:
        if v.twin is not None:  # a copy and its original: one line for the pair
            pair = frozenset((v.entry.folder, v.twin))
            if pair in pairs:
                continue
            pairs.add(pair)
        if (h := hint(v)) and not _rename(v):  # those: one note for all of them
            hints.append(h)
    below = [row for h in hints for row in blocks.wrapped(h)] + rename_note(views) + needs_you(views)
    return table(views, now) + ([""] + below if below else [])


def browse(views: list[View], chosen: int = 0) -> View:
    """`list` and `status` in a terminal whose window holds two panes: the migrations with their marks on the left,
    status's lines for the one under the cursor on the right; O opens its folder and R its report. A page that only
    shows: what to do next is the command its right pane names. Each migration is read again as the page asks (one
    left open beside a run follows it). The one under the cursor when the page was left."""
    marks: list[tuple[str, terminal.Colour]] = []

    def listed() -> list[tuple[str, str]]:
        with contextlib.suppress(config.ConfigError):  # the list can't be read just now: as it was, till the next read
            fresh = index.views()  # the same migrations, as they are now
            here = {v.entry.folder: v for v in fresh}
            # one renamed meanwhile is found by its id, among the folders no row has: a deleted copy is missing, not
            # its original a second time
            moved = {v.entry.id: v for v in fresh if v.entry.folder not in {w.entry.folder for w in views}}
            views[:] = [here.get(v.entry.folder) or moved.get(v.entry.id) or View(v.entry, "missing") for v in views]
        marks[:] = [mark(v, needs=True) for v in views]
        return [(f"{terminal.paint(state[0], colour)} {terminal.printable(v.entry.name)}", when(v))
                for v, (state, colour) in zip(views, marks)]

    def summary() -> list[str]:
        counts = Counter((state.split(" ", 1)[1], colour) for state, colour in marks)
        return [terminal.paint(f"{n} {word}", colour) for (word, colour), n in counts.items()]

    try:
        place = terminal.printable(terminal.short_path(config.migrations_path()))
    except config.ConfigError:  # a broken config.json: the page still shows what is listed
        place = ""

    def folder(i: int) -> str | None:
        where = views[i].entry.folder
        with contextlib.suppress(OSError):  # one this account can't look into is not there for it
            if where.is_dir():
                return terminal.open_link(str(where))
        return t("term.no_open", path=terminal.printable(terminal.short_path(where)))

    def report(i: int) -> str | None:
        page = Migration(views[i].entry.folder).report
        with contextlib.suppress(OSError):
            if page.is_file():
                return terminal.open_link(str(page))
        return t("list.no_report", name=terminal.printable(views[i].entry.name))

    at = terminal.browse(t("list.page"), place, summary, t("list.page"), listed,
                         lambda i, width: detail(views[i], width), sel=chosen, hint=[t("list.keys.move")],
                         more=t("list.keys.more"), leave=t("list.keys.leave"),
                         on={"o": (t("list.keys.folder"), folder), "r": (t("list.keys.report"), report)})
    return views[at]


def screen_fits() -> bool:
    """`browse`'s place: a terminal on both ends (a pipe or a file gets the printed lines) with a window for it."""
    return blocks.columns() != blocks.UNWRAPPED and terminal.roomy()


def finish_failed(end: dict, name: str, folder: Path) -> str:
    """The finish's own text from the key, path and reason run-end keeps: it names the folder and the command."""
    key = end.get("key") if end.get("key") in ("finish.failed", "finish.in_use", "finish.target_exists") \
        else "finish.failed"
    return t(str(key), name=name, path=terminal.short_path(str(end.get("path", folder))),
             why=end.get("why") or end.get("text") or "?")


def _why(v: View) -> str:
    if v.state == "answer":
        return t("status.answer")
    if v.state == "waiting":
        p = pause.opened(Migration(v.entry.folder), v.runs) or {}
        since = index._time(p)
        return t("status.waiting", when=pause.clock(since.timestamp()) if since else "?",
                 cause=pause.cause_text(v.detail, p.get("params")))
    if v.state == "done" and v.detail in ("no-progress", "final-build-failed"):
        return t(f"status.why.{v.detail}")
    if v.state == "running":
        since = _run_since(v)
        return t("status.running_for", time=duration((datetime.now(timezone.utc) - since).total_seconds())) \
            + " · " + left_text(estimate.of(Migration(v.entry.folder), v.runs)) if since else ""
    if v.state != "stopped":
        return ""
    starts = [r for r in v.runs if r.get("type") == "run-start"]
    end = _end(v)
    if v.detail == "finish-failed" and end.get("key"):  # an older run's end keeps only its text
        return finish_failed(end, continue_command(v.entry.folder).removeprefix("harmonify migrate "), v.entry.folder)
    params = {"n": end.get("n", "?"), "text": end.get("text") or "?", **disk_params(end)}
    if v.detail in NEEDS_YOU:  # the migration's AI names its tool, provider and login command
        from harmonify.cli.migrate import ending_params  # not at import: migrate imports this module

        params = ending_params(Migration(v.entry.folder), v.detail, params["text"]) | params
    if v.detail == "cap":
        params["n"] = starts[-1].get("max_rounds", "?") if starts else "?"
    return t(f"status.why.{v.detail}", **params) if v.detail in WHY else ""


def _end(v: View) -> dict:
    return next((r for r in reversed(v.runs) if r.get("type") == "run-end"), {})


def _stamp(d: datetime | None) -> str:
    return f"{_local(d):%Y-%m-%d %H:%M}" if d else ""


def _took(runs: list[dict]) -> str:
    seconds = records.round_seconds(records.without_follow_up(runs))  # the migration's own rounds
    return duration(seconds) if seconds else ""


def _phones(start: dict) -> str:
    serial, source = start.get("hm_serial"), start.get("source")
    if not serial:
        return ""
    if source == "emulator":
        where = t("status.source.emulator")
    elif source in ("simulator", "iphone"):
        where = t(f"status.source.{source}")
    elif source and source != "?":
        where = t("status.source.phone", serial=source)
    else:
        return t("status.phones", serial=serial, source="?")
    return t("status.phones", serial=serial, source=where)


def _head(v: View, width: int) -> list[str]:
    """status's first line: the bold name, the state's mark and word in its colour, when it ended in grey ("by you,
    2026-11-04 08:28" when the user stopped it)."""
    state, colour = mark(v)
    ended = _stamp(v.since) if v.state in ("stopped", "done") else ""
    ended = t("status.by_you", when=ended) if ended and v.state == "stopped" and v.detail == "stopped" else ended
    name = terminal.printable(v.entry.name)  # a renamed folder's name can hold anything
    rows = terminal.wrap(f"{name}   {state}" + (f" {ended}" if ended else ""), width, "  ", [name, state, ended])
    return blocks.painted([rows[0][2:], *rows[1:]], [(name, "bold"), (state, colour), (ended, "grey")])


def detail(v: View, width: int | None = None) -> list[str]:
    """`status NAME`: one migration, by state: its name and state, why, the feature counts, label/value rows (paths
    grey, as ~/…) wrapped to `width` (the window's), its log folder, the next step in bold, then the don't-share line;
    no log nor share line when its folder is known not to be there (missing, unavailable)."""
    e, m = v.entry, Migration(v.entry.folder)
    here = v.state not in ("missing", "unavailable")
    record = (index._record(e.folder) or {}) if here else {}
    start = next((r for r in reversed(v.runs) if r.get("type") == "run-start"), {})
    usable = not (here and layout.bad_name(e.folder))  # else: no command for it, each would refuse; its hint says to rename it
    # the first line says "by you"; a refused folder: its AI and commands can't be read, the hint says what to do
    why = "" if not usable or v.state == "stopped" and v.detail == "stopped" else _why(v)
    told: list[str] = []  # what the state means and what to do, under the first line
    if v.state == "waiting" and v.detail == "usage-limit" and \
            "retry" not in ((pause.opened(m, v.runs) or {}).get("params") or {}):  # a real reset, not a next try
        told.append(t("pause.usage_limit.then"))
    if v.state == "waiting":  # a device wait: what to do and what ends it
        p = pause.opened(m, v.runs) or {}
        told[:0] = pause.then_lines(v.detail, pause.with_declined(v.runs, p))
    if usable and v.state == "running" and (session := records.open_session(m, v.runs)) is not None:
        doing = activity.Activity(m.work, None, backend := ai.of(record))  # names the open tool's word
        doing.fix = session.get("type") == "build-fix-round"  # its words come from the tools' names alone
        if (s := stream.status_of(m.sessions / session["stream"], backend, doing.feed)) and (said := ai_now(s, doing.word())):
            told.append(terminal.printable(" · ".join(said)))  # the live screen's line, no mark
    if usable and v.state == "stopped" and v.detail == "crash-loop" and \
            (command := ai.of(index._record(v.entry.folder) or {}).fix(_end(v).get("text") or "")):
        told.insert(0, t("end.fix", command=command))
    from harmonify.android import build  # not at import: the build reaches this module for its notices

    built = record.get("android_build")
    if usable and v.state != "done" and isinstance(built, dict) and built.get("outcome") == "source-only" and \
            built.get("why") in build.REOPEN:  # how to build the original later
        told.insert(0, t(build.REOPEN[str(built["why"])], name=_name(v)))
    if v.state == "done" and v.detail == "no-progress":
        told.insert(0, t("end.no_progress.next", project=terminal.short_path(finish.project_dir(m))))
    if usable and v.state == "done" and v.detail == "final-build-failed":
        from harmonify.cli.migrate import build_failed_next  # not at import: migrate imports this module

        told.insert(0, build_failed_next(m))

    def grey(p: object) -> tuple[str, terminal.Colour]:
        return terminal.printable(terminal.short_path(str(p))), "grey"  # the project's own folder names

    rows: list[tuple[str, str] | tuple[str, str, terminal.Colour]] = [
        ("app", terminal.printable(e.app)),
        ("project", *grey(record["project"])) if here and record.get("project") else ("project", ""),
        ("folder", *grey(e.folder))]
    if v.state in ("running", "waiting", "answer"):
        rows += [("ai", rules.ai_words(start) if start and _run_since(v) else ""),
                 ("phones", _phones(records.devices(v.runs)) if _run_since(v) else ""),
                 ("started", _stamp(_run_since(v)))]
    if v.state == "done":
        rows += [("took", _took(records.with_unended(m, v.runs))), ("report", *grey(m.report)) if m.report.is_file() else ("report", ""),
                 ("project_out", *grey(finish.project_dir(m)))]
    if here:
        rows.append(("log", *grey(m.logs)))
    labelled = [(t(f"status.label.{k}") if k else "", *rest) for k, *rest in rows]
    w = width or blocks.columns()
    counts = activity.so_far(m) if here else None
    pad = max(terminal._width(r[0]) for r in labelled if r[1]) + 3
    features = []
    if counts:
        label = t("status.label.features")
        pad = max(pad, terminal._width(label) + 3)
        line = blocks.counts_line(counts, final=v.state == "done", width=w,
                                  lead="  " + label + " " * (pad - terminal._width(label)))
        features = line.split("\n") if line else []
    command = continue_command(e.folder)
    said = [row for line in [why, *told] if line for row in blocks._hang("  ", line, w, [command])]
    lines = said + features + blocks.rows(labelled, w, pad=pad)
    h = hint(v)
    step = "" if not usable or v.state != "stopped" else unsupported(e.name) if watch_tv_or_car(m, e) else \
        t("status.to_continue", command=command)
    nxt = [] if not step else blocks.wrapped(step, w) if command not in step else \
        blocks.painted(terminal.wrap(step, w, "", [command]), [(step[:step.index(command)].rstrip(), "bold")])
    share = [terminal.paint(row, "grey") for row in blocks.wrapped(t("status.no_share"), w)] if here else []
    return blocks.screen(_head(v, w) + lines, blocks.wrapped(h, w) if h else [], nxt, share)


def pick(arg: str | None, command: str = "status") -> Entry:
    """The migration `arg` names (a folder, a full name, or an app: newest first); every migration when None. Several:
    a pick list (Esc: exit 1, nothing done), NotATerminal with the choices outside a terminal. A name several entries
    share (copies in different folders) shows as their folders; for `remove`, copies of one name ask which copy."""
    found = index.find(arg) if arg else index.entries()
    if len(found) == 1:
        return found[0]
    if not found:
        names = [e.name for e in index.entries()]
        if not names:
            raise config.ConfigError.keyed("status.none")
        raise config.ConfigError.keyed("status.unknown", name=arg, names=", ".join(names))
    names = [e.name for e in found]
    options = [terminal.printable(str(e.folder) if names.count(e.name) > 1 else e.name) for e in found]
    copies = command == "remove" and len(set(names)) == 1
    i = terminal.menu(t("remove.pick_copy", name=names[0]) if copies else t("status.pick"), options)
    if i is None:
        raise SystemExit(1)
    return found[i]


def unfinished() -> list[str]:
    """Bare `harmonify`'s block: the running migration and each stopped one with its continue command. [] when there
    are none, or when the settings or the index can't be read: bare harmonify never fails on them."""
    try:
        views = [v for v in index.views() if v.state in ("running", "waiting", "answer", "stopped")]
    except (Exception, config.ConfigError):  # ConfigError is a SystemExit
        return []
    if not views:
        return []
    lines = [t("bare.unfinished")]
    for v in views:
        if v.state == "stopped" and not _rename(v) and watch_tv_or_car(Migration(v.entry.folder), v.entry):
            remove = remove_command(v.entry.name)  # no continue command: it would refuse
            lines += blocks._hang("  ", t("bare.unsupported", name=v.entry.name, remove=remove), blocks.columns(),
                                  [remove])
            continue
        lines.append("  " + (t("bare.running", name=v.entry.name) if v.state in ("running", "waiting", "answer") else
                             t("bare.rename", name=v.entry.name) if _rename(v) else  # no command: it would refuse
                             t("bare.stopped", name=v.entry.name, command=continue_command(v.entry.folder))))
    return lines
