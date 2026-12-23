"""The report as one HTML page (template.html filled from facts and source_size), and its write into the migration folder.
Every value is HTML-escaped; harmonify's own `code` spans become <code> after escaping."""

from __future__ import annotations

import contextlib
import html
import importlib.metadata
import os
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from string import Template
from typing import Literal

from harmonify import channel, masking
from harmonify.cli import migrations
from harmonify.migration import finish, language, own_project, project_signing, records, source_platform
from harmonify.migration.layout import Migration
from harmonify.report import facts, source_size
from harmonify.report.facts import LANG, tr
from harmonify.report.source_size import XML_LANGUAGE, Lines
from harmonify.system import files
from harmonify.system import host as system_host

# the page holds the report once, in the migration's language (migration.language.report). {{text}}: one of the
# template's own texts, in that language
PAGE, BODY = (Template(part) for part in
              (Path(__file__).parent / "template.html").read_text(encoding="utf-8").split("<!-- body -->\n"))
OWN_TEXT = re.compile(r"\{\{(.+?)\}\}")
LANGS = {"en": "en", "zh": "zh-Hans"}  # the page's lang attribute
NOT_RECORDED = "not recorded"
PLATFORMS = {"android": "Android", "ios": "iOS"}  # the record's source_platform as the header names it
NAMED_SHOWN = 20
KINDS_SHOWN = 5
SUMMARY_CHARS = 4000
SUMMARY_CUT = "The AI's summary is longer; the rest isn't shown."
# the AI's Markdown marks, kept text in a group: `code` (its inside as written), **bold**, __bold__, [text](url) and
# ![alt](src) with one level of brackets in the url
MARKS = re.compile(r"`([^`\n]+)`|\*\*(?=\S)(.+?)(?<=\S)\*\*|(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)"
                   r"|!?\[([^\]\n]+)\]\((?:[^()\s]|\([^()\s]*\))*\)")
HEADING = re.compile(r"^#{1,6}(?: |$)", re.MULTILINE)
STALE = 3600  # seconds after which a .report-*.tmp is a killed write's leftover


def _e(text: object) -> str:
    return html.escape(str(text))


def _code(text: str) -> str:
    return re.sub(r"`([^`\n]+)`", r"<code>\1</code>", _e(text))


def _marks(text: str) -> str:
    return MARKS.sub(lambda g: g[1] if g[1] is not None else _marks(next(x for x in g.groups()[1:] if x is not None)),
                     text)


def _ai_text(text: str, project: str) -> str:
    """The AI's words as plain text: masked, paths as the customer's folders, cut to whole lines within SUMMARY_CHARS
    (a first line longer than that at its last space), escaped, then Markdown marks and heading #s taken away (no tag
    is ever made; never `_code`, which would escape again). The dd's `pre-line` keeps the lines."""
    text = facts.customer_paths(masking.active().text(facts.ai_text(text)), project).strip()
    if len(text) > SUMMARY_CHARS:
        lines, kept, size = text.split("\n"), [], -1
        for line in lines:
            size += len(line) + 1
            if size > SUMMARY_CHARS:
                break
            kept.append(line)
        text = "\n".join((kept or [lines[0][:SUMMARY_CHARS + 1].rsplit(" ", 1)[0][:SUMMARY_CHARS]]) + [tr(SUMMARY_CUT)])
    return _plain(text)


def _plain(text: str) -> str:
    """Escaped, then the AI's Markdown marks and heading #s taken away: no tag is ever made."""
    return HEADING.sub("", _marks(_e(text)))


def _n(n: int) -> str:
    """Token counts, the only form: millions with two decimals ("2.03 M"), "under 0.01 M" below 5,000, "0"."""
    if not n:
        return "0"
    return tr("under 0.01\u00a0M") if n < 5_000 else f"{n / 1e6:,.2f}\u00a0M"


_plural = facts.count


def _which(ns: list[int]) -> str:
    if LANG.get() == "zh":
        return f"第 {'、'.join(map(str, ns))} 轮"
    return ("round " if len(ns) == 1 else "rounds ") + ", ".join(map(str, ns))


def _kv(label: str, value: str, cls: str = "") -> str:
    return f"  <dt>{_e(label)}</dt><dd{f' class=\"{cls}\"' if cls else ''}>{value}</dd>\n"


def _rows(rows: list[facts.Row]) -> str:
    """List rows: a fact per line (the AI's words as plain text), each action in grey under them; a row with no lines
    is left out."""
    out = ""
    for r in rows:
        if r.lines:
            body = "".join(f"<div>{_plain(line) if i < r.ai else _code(line)}</div>" for i, line in enumerate(r.lines))
            body += "".join(f'<p class="todo">{_code(a)}</p>' for a in (r.action or "").split("\n") if a)
            out += _kv(r.label, body)
    return out


def _setup(rows: list[facts.Row]) -> str:
    """Needs your setup: each row opens like a feature group, its count at the right, and starts open unless it is
    `folded`. Inside, a list of things, each with its reason in grey (a to-do list's things with how many features wait
    for each; the AI's items, "<what>: <what to do>", split at the colon), then harmonify's own lines and, in grey,
    what to do."""
    out = ""
    for r in rows:
        # the AI's words are masked here, before their marks go and their case changes: the page's mask matches a
        # secret exactly. "：": an item's Chinese translation
        mask = masking.active().text
        things = [*((mask(what), n, mask(why), waits, guides) for what, n, why, waits, guides in r.parts),
                  *((what, "", todo.strip()[:1].upper() + todo.strip()[1:], [], guides) for (what, todo), guides in zip(
                      ((*re.split(r": |：", mask(x), maxsplit=1), "")[:2] for x in r.lines[:r.ai]), r.guides,
                      strict=True))]
        which = _e(facts.tr("Which features"))
        body = "".join(
            f'<li><div class="head"><span>{_plain(what)}</span><span>{_e(n)}</span></div>'
            + (f'<div class="why">{_plain(why)}</div>' if why else "")
            + ('<div class="why">' + " · ".join(
                f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(label)} ↗</a>' for label, url in guides)
               + "</div>" if guides else "")
            + (f"<details><summary>{which}</summary><ul>" + "".join(
                f"<li>{_plain(mask(feature))}" + (f'<div class="why">{_plain(mask(own))}</div>' if own else "") + "</li>"
                for feature, own in waits) + "</ul></details>" if waits else "") + "</li>"
            for what, n, why, waits, guides in things)
        body = (f'<ul class="wait">{body}</ul>' if body else "") + "".join(
            f"<div>{_code(line)}</div>" for line in r.lines[r.ai:])
        if body:
            body += "".join(f'<p class="todo">{_code(a)}</p>' for a in (r.action or "").split("\n") if a)
            out += (f'<details{"" if r.folded else " open"}><summary><span class="mn">{_e(r.label)}</span>'
                    f'<span class="cnt">{_e(r.count)}</span></summary><div class="body lines">{body}</div></details>\n')
    return out


def _tr(cells: list[str], cls: str = "", text: int = 1, labels: list[str] | None = None) -> str:
    """The first `text` cells are text, the rest numbers (all already escaped); `labels`: each cell's column name, shown
    beside it when a narrow screen shows the table as cards."""
    at = [f' data-label="{_e(tr(label))}"' for label in labels] if labels else [""] * len(cells)
    tds = "".join(f"<td{a}>{c}</td>" for a, c in zip(at[:text], cells[:text])) + \
        "".join(f'<td class="num"{a}>{c}</td>' for a, c in zip(at[text:], cells[text:]))
    return f'<tr{f" class=\"{cls}\"" if cls else ""}>{tds}</tr>\n'


def _head(heads: list[str], text: int = 1) -> str:
    ths = "".join(f"<th>{tr(h)}</th>" for h in heads[:text]) + \
        "".join(f'<th class="num">{tr(h)}</th>' for h in heads[text:])
    return f"<thead><tr>{ths}</tr></thead>"


def _table(heads: list[str], rows: str) -> str:
    return f'<table class="t">\n  {_head(heads)}\n{rows}</table>\n'


UNTRANSLATED = "Some of the AI's own words below are not translated into Chinese, so they are shown as the AI wrote them."
DEV_COPY = "{version} (a development copy, not a release)"  # the footer's version
NOT_COUNTED, NOT_TIMED = "not counted", "not timed"
HEADS = ["Round", "Started", "Time", "Turns", "Input", "Output", "Output/s"]
INPUT_CACHED = "{input} ({cached} cached)"
TIME_LABEL = "run time, {rounds}"
# what each headline number is, in its "?"
TIME_TIP = ("The time harmonify spent migrating your app: its AI rounds, builds, installs and checks. Time spent waiting "
            "(for a usage limit to reset, the network, a phone or your answer) is left out, because no migration work "
            "happens while it waits. Any waiting is shown under the number.")
TOKENS_TIP = ("The text your AI tool read (input) and wrote (output) for this migration. Cached input is text it read "
              "again from its cache instead of anew.")
LINES_TIP = ("The app's code, with the library source it builds from, counted the SEI way: every line that holds code, "
             "without blank lines or comment-only lines. Tests, build scripts and data files, a library's too, aren't "
             "code here. Source app size shows each part.")
# and what each number of the score's row is, by Figure.key
SCORE_TIPS = {
    "migrated": ("Features that are in the new app, whether they match the original or differ from it. The phone's "
                 "result counts first; where the phone couldn't reach a feature, the source code check's answer does."),
    "match": ("Features that do the same in the new app as in the original: those seen working on the phone, plus "
              "those the source code check found matching where the phone couldn't reach them."),
    "seen": ("Features that were run on the HarmonyOS phone and worked like the original. A feature the phone couldn't "
             "reach doesn't count here, even when the source code check found it matching."),
    "missing": "Features the source code check found missing from the new app. Each is named below, under Features.",
}
WAITING = ("Waiting: the time harmonify paused the run, for a usage limit to reset, the network or the AI service to "
           "come back, a phone, or your answer.")
PASS_NAMES = {"maker": "first look", "missing": "second look for missing features"}
PASS_TRIED = " ({k} try)"
WHY_ERROR = " The error: {text}"
WAITED = " harmonify waited {wait} and went on with round {next}."
# one short line for a unit that wasn't fully counted; {Unit} reads at the start of a sentence, {unit} mid-sentence
# a request still running at the stop has no count yet, and a count saved by an older harmonify can lack a finished
# one too (session_log.CodexLog): "may" holds for both
WHY_CUT = "{Unit} was stopped before it ended, so some of its token use may be missing."
# Claude Code's transcript has no compaction or web page summary requests (Codex's log has every finished one),
# however the session ended
WHY_LOG_GAP = ("Claude Code's log of it leaves out {running}the requests that summarise a long conversation or a web "
               "page, so its real use is somewhat higher.")
WHY_CUT_CLAUDE = "{Unit} was stopped before it ended. " + WHY_LOG_GAP.replace("{running}", "a request still running then and ")
WHY_CRASHED = "{tool} ended {unit} by itself before its final report, so some of its token use may be missing."
WHY_UNREAD = "Part of {tool}'s log of {unit} couldn't be read, so some of its requests may be missing."
WHY_FAILED = "{Unit} ended with an error from the AI service; the request that failed isn't included."
WHY_FAILED_NONE = "{Unit} isn't included: it ended with an error from the AI service before {tool} reported its token use."
WHY_NO_COUNT = ("{Unit} isn't included: it was stopped before {tool} reported its token use, and {tool}'s log of it "
                "couldn't be read.")
WHY_REPLIES = "The output of {unit} isn't included: {tool}'s log of it couldn't be read."
WHY_PARTLY = "{Unit} was stopped after {tool}'s last report of its token use; the part after that isn't included."
EXTRA_NAMES = ("the feature list", "the build fix", "the code check", "the translation", "the re-sort")  # in notes
EXTRA_LABELS = ("Feature list", "Build fix", "Code check", "Translation", "Re-sort")  # their rows
RESORT_NOTE = ("Re-sort: the AI's read-only session at a fix's start, giving the reasons an older harmonify wrote "
               "for blocked features today's category. Its time isn't in the total.")
TRANSLATE_NOTE = ("Translation: the AI's read-only session after the run, translating its own words into this "
                  "report's Chinese. Its time isn't in the total.")
# a round's time keeps the pauses during it, the top's run time none
TOTAL_TIME = ("The Total row is the time in rounds, with the pauses during them; the run time at the top leaves every "
              "pause out but counts harmonify's final build and install.")
TOTAL_TIME_BUILD = ("The Total row is the time in rounds and in the build fix, with the pauses during them; the run time at "
                    "the top leaves every pause out but counts harmonify's final build and install.")
# before round 1: the Total row is the build fix alone, and the run time has harmonify's own builds beside it
TOTAL_TIME_EARLY = ("The Total row is the time of the AI's sessions above, with the pauses during them. The run time at "
                    "the top is the whole run without its pauses: it also counts harmonify's own {tool} builds of your "
                    "app and its setup.")
TIME_AI, TIME_OWN = "AI sessions", "harmonify's own builds and setup"  # the run time's two parts, under it
TIME_TIP_EARLY = ("The time harmonify spent on your app so far: the AI's sessions and harmonify's own builds and setup. "
                  "Time spent waiting (for a usage limit to reset, the network, a phone or your answer) is left out. Any "
                  "waiting is shown under the number.")
DIFF_FOLDED = 30  # lines: a longer diff is folded
LIST_BESIDE = "The feature list was made beside round 1, so its time isn't in the total."
CHECK_NOTE = ("Code check: the AI's read-only session after the last round, checking features in the code. Its time isn't "
              "in the total.")
BUILD_NOTE = "Build fix: the AI's sessions working on your Android app's build, before the rounds."
BUILD_NOTE_IOS = "Build fix: the AI's sessions working on your iOS app's build, before the rounds."
CHECK_NOTE_EARLY = ("Code check: the AI's read-only session before round 1, checking which features your HarmonyOS "
                    "project already has.")  # with --into and --skip-existing
BUILD_NOTE_EARLY = "Build fix: the AI's sessions working on your {platform} app's build."  # no round yet
# What to do next before round 1: while the original app doesn't build yet, and once it does
STEP_BUILDING = ("harmonify was still making your {platform} app build when the run stopped. Continue with {command}: the "
                 "build fix goes on with the AI's changes so far.")
STEP_BUILT = "The run stopped before the migration's first round. Continue with {command}."
DIFF = "The changes, line by line"
COLUMNS = ("A round is one session of the AI tool. Turns: the AI's replies, from {tool}'s own log of the session. Input: "
           "all the text the AI read; in brackets, the part the AI service read again from its cache. Output includes "
           "the AI's {thinking}.")
SPEED = ("Output/s: output per second of the session's time outside tool calls, measured by harmonify; it includes "
         "{tool}'s start-up and any retries. The total covers {rounds}.")
NO_TIME = ("Time not recorded for {rounds}: harmonify didn't record its end (it was stopped from outside, or it ran "
           "before harmonify kept these records).")
OLD = "Output/s of {rounds}: over the whole time, tool calls included, as harmonify didn't time tool calls then."
UNTIMED = ("Output/s not timed for {rounds}: too short to time, harmonify didn't record its time, or a session's output "
           "isn't known.")
UNENDED = "Time of {rounds}: up to the last activity seen; harmonify was closed."
TURNS_RESULT = ("Turns of {rounds}: Claude Code's own count at the session's end, as its log of the session wasn't "
                "read; it counts about one more per session than the replies.")


def _state(counted: facts.Counted, source: facts.Source,
           failed: bool) -> Literal["none", "tool", "error", "requests", "replies"]:
    """Which note a round or pass gets: none; partly from the AI tool's final count; full only up to the error (a
    failed one); partly from the requests the tool finished, or from the replies Claude Code streamed (no output)."""
    if counted == "none":
        return "none"
    if counted == "full":
        return "error"
    return source


def _ordinal(k: int) -> str:
    if LANG.get() == "zh":
        return str(k)
    return f"{k}th" if 10 <= k % 100 <= 13 else f"{k}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(k % 10, 'th')}"


class _Rounds:
    """The Time and tokens table, its totals and notes: only the AI tool's final counts, every other cell says why."""

    def __init__(self, rounds: list[facts.Round], tool: str, listed: facts.ListUsage, pauses: list[facts.Pause],
                 built: facts.ListUsage, checked: facts.ListUsage, ios: bool = False, waiting: float = 0.0,
                 translated: facts.ListUsage | None = None, resorted: facts.ListUsage | None = None,
                 early: bool = False):
        self.rounds, self.tool, self.listed, self.pauses, self.built = rounds, tool, listed, pauses, built
        self.checked, self.ios, self.waiting, self.early = checked, ios, waiting, early
        none = facts.ListUsage([0, 0, 0, 0], None, None, [], None, None, None)
        self.translated, self.resorted = translated or none, resorted or none
        # the sessions beside the rounds, in EXTRA_NAMES' order
        self.passes = passes = (listed, built, checked, self.translated, self.resorted)
        self.counted = [r for r in rounds if r.counted != "none"]
        # the feature list, the build fix and the code check: the extra rows counted in the totals
        self.extras = [u for u in passes if u.counted not in (None, "none")]
        self.timed = [r for r in rounds if r.speed_basis is not None]
        self.timed_extras = [(tr(name), u) for name, u in zip(EXTRA_NAMES, passes) if u.speed_basis is not None]
        starts = [r.start for r in rounds if r.start] + [u.start for u in passes if u.start]
        first = next(iter(starts), None)
        self.one_day = first is not None and all(facts.day(t) == facts.day(first) for t in starts)

    def sums(self) -> list[int]:
        """The counted figures: input (new, so cache writes too), cache reads, output."""
        out = [sum(r.input + r.cache_write for r in self.counted), sum(r.cache_read for r in self.counted),
               sum(r.output or 0 for r in self.counted)]
        for u in self.extras:  # a row whose output isn't counted adds none: the totals are what the rows show
            i, cw, cr, o = u.tokens
            out = [out[0] + i + cw, out[1] + cr, out[2] + (0 if u.no_output else o)]
        return out

    def anything_counted(self) -> bool:
        return bool(self.counted or self.extras)

    def speed(self) -> float | None:
        """Output a second over the run: everything timed, its output over its time, never an average of rates."""
        timed = [(r.output or 0, r.speed_basis or 0) for r in self.timed] + \
            [(u.speed_output, u.speed_basis or 0) for _, u in self.timed_extras]
        return sum(o for o, _ in timed) / sum(b for _, b in timed) if timed else None

    def labels(self, first: str = "") -> list[str]:
        """The column names; the first is "Round" on a round's row ("Round 2" as a card), else none."""
        return [first, *HEADS[1:]]

    def head(self) -> str:
        return _head(self.labels(HEADS[0]), text=2)

    def _start(self, t: datetime | None) -> str:
        return tr(NOT_RECORDED) if t is None else f"{facts._local(t):%H:%M}" if self.one_day else facts.when(t)

    def table(self) -> str:
        rows = ""
        not_counted, not_recorded, not_timed = tr(NOT_COUNTED), tr(NOT_RECORDED), tr(NOT_TIMED)
        for r in self.rounds:
            none = r.counted == "none"
            tokens = [not_counted] * 2 if none else [_input(r.input + r.cache_write, r.cache_read),
                                                     not_counted if r.output is None else _n(r.output)]
            rows += _tr([str(r.n), self._start(r.start),
                         facts._duration(r.seconds) if r.seconds is not None else not_recorded,
                         f"{r.turns:,}" if r.turns is not None else not_counted, *tokens,
                         not_counted if r.output is None else _rate(r.output / r.speed_basis) if r.speed_basis
                         else not_timed], text=2, labels=self.labels(HEADS[0]))
        turns = [r.turns for r in self.rounds if r.turns is not None]
        for label, lu in zip(EXTRA_LABELS, self.passes):
            if lu.counted is None:
                continue
            i, cw, cr, o = lu.tokens
            tokens = [_input(i + cw, cr), not_counted if lu.no_output else _n(o)] if lu.counted != "none" \
                else [not_counted] * 2
            if lu.turns is not None:  # a pass whose turns aren't counted: not counted, never 0
                turns.append(lu.turns)
            rows += _tr([_e(tr(label)), self._start(lu.start),
                         facts._duration(lu.seconds) if lu.seconds is not None else not_recorded,
                         f"{lu.turns:,}" if lu.turns is not None else not_counted, *tokens,
                         not_counted if lu.counted == "none" or lu.no_output else _rate(lu.speed_output / lu.speed_basis)
                         if lu.speed_basis
                         else not_timed], text=2, labels=self.labels())
        # the build fix ran alone, before round 1: its time is in the total (the feature list's ran beside round 1)
        times = [r.seconds for r in self.rounds if r.seconds is not None] + \
            ([self.built.seconds] if self.built.seconds is not None else []) + self.alone()
        rows += _tr([_e(tr("Total")), "", facts._duration(sum(times)) if times else not_recorded,
                     f"{sum(turns):,}" if turns else not_counted,
                     *([_input(*self.sums()[:2]), _n(self.sums()[2])] if self.anything_counted() else [not_counted] * 2),
                     _rate(speed) if (speed := self.speed()) is not None else not_timed], "total", text=2,
                    labels=self.labels())
        return rows

    def alone(self) -> list[float]:
        """Before round 1 the feature list, and the code check of a project the customer brought, ran with no
        round beside them: their time is the AI's own, in the total."""
        return [u.seconds for u in (self.listed, self.checked) if u.seconds is not None] if self.early else []

    def _reason(self, unit: str, item: facts.Round | facts.ListPass) -> str:
        """The one line for a unit that wasn't fully counted (several sentences when several apply, joined by a space)."""
        error = tr(WHY_ERROR).format(text=item.failed_text) if item.failed_text else ""
        state = _state(item.counted, item.source, item.failed)
        say = {"Unit": f"{unit[:1].upper()}{unit[1:]}", "unit": unit, "tool": _tool(item)}
        if state == "none":
            return (tr(WHY_FAILED_NONE).format(**say) + error) if item.failed else tr(WHY_NO_COUNT).format(**say)
        if state == "replies":
            return tr(WHY_REPLIES).format(**say)
        if state == "tool":
            return tr(WHY_PARTLY).format(**say) + error
        cut = WHY_CUT_CLAUDE if _tool(item) == "Claude Code" else WHY_CUT
        sentences = [tr(cut).format(**say)] if item.closed or item.ended_early == "stopped" else \
            [tr(WHY_CRASHED).format(**say)] + ([tr(WHY_LOG_GAP).format(running="")] if _tool(item) == "Claude Code"
                                              else []) if item.ended_early == "crashed" else []
        if state == "requests" and item.unread:
            sentences.append(tr(WHY_UNREAD).format(**say))
        if state == "error" or item.failed:
            sentences.append(tr(WHY_FAILED).format(**say) + error)
        return tr(" ").join(sentences)

    def _coverage(self) -> str:
        """What the totals leave out, then what the total time is."""
        if self.early:
            return tr(TOTAL_TIME_EARLY).format(tool="Xcode" if self.ios else "Gradle")
        return tr(TOTAL_TIME if self.built.counted is None else TOTAL_TIME_BUILD)

    def notes(self) -> str:
        notes = []
        for r in self.rounds:
            if r.counted == "full" and not r.failed:
                continue
            text = self._reason(tr("round {n}").format(n=r.n), r)
            if r.failed:
                after = next((p for p in self.pauses if p.after == r.n), None)
                if after is not None and after.seconds is not None and after.ended:
                    text += tr(WAITED).format(wait=facts._wait(after.seconds), next=r.n + 1)
            notes.append(text)
        for p in self.listed.short:
            tried = tr(PASS_TRIED).format(k=_ordinal(p.tried)) if p.tried >= 2 else ""
            notes.append(self._reason(tr("the feature list's {name}{tried}").format(name=tr(PASS_NAMES[p.name]),
                                                                                   tried=tried), p))
        for p in self.built.short:  # a build-fix round not fully counted, or failed (no pause follows one)
            notes.append(self._reason(tr("build fix round {n}").format(n=p.tried), p))
        for unit, usage in (("the code check", self.checked), ("the translation", self.translated),
                            ("the re-sort", self.resorted)):
            for p in usage.short:  # a check stopped and run again on the continue: each of its sessions
                tried = tr(PASS_TRIED).format(k=_ordinal(p.tried)) if p.tried >= 2 else ""
                notes.append(self._reason(tr(unit) + tried, p))
        notes.append(self._coverage())
        if self.listed.counted is not None and not self.early:
            notes.append(tr(LIST_BESIDE))
        if self.built.counted is not None and self.early:
            notes.append(tr(BUILD_NOTE_EARLY).format(platform="iOS" if self.ios else "Android"))
        elif self.built.counted is not None:
            notes.append(tr(BUILD_NOTE_IOS if self.ios else BUILD_NOTE))
        if self.checked.counted is not None:
            notes.append(tr(CHECK_NOTE_EARLY if self.early else CHECK_NOTE))
        if self.translated.counted is not None:
            notes.append(tr(TRANSLATE_NOTE))
        if self.resorted.counted is not None:
            notes.append(tr(RESORT_NOTE))
        notes.append(tr(COLUMNS).format(tool=self.tool, thinking=tr("reasoning" if self.tool == "Codex" else "thinking")))
        if self.timed or self.timed_extras:
            notes.append(tr(SPEED).format(tool=self.tool, rounds=self._timed_names([r.n for r in self.timed],
                                                                                   [n for n, _ in self.timed_extras])))
        extras = tuple(zip(map(tr, EXTRA_NAMES), self.passes))
        no_time = [r.n for r in self.rounds if r.seconds is None]
        no_time_extras = [n for n, u in extras if u.counted is not None and u.seconds is None]
        if no_time or no_time_extras:
            notes.append(tr(NO_TIME).format(rounds=self._timed_names(no_time, no_time_extras)))
        # the "Time not recorded" note covers a round with no record
        old = [r.n for r in self.rounds if r.old and r.speed_basis is not None]
        whole = [n for n, u in self.timed_extras if u.whole]
        if old or whole:
            notes.append(tr(OLD).format(rounds=self._timed_names(old, whole)))
        untimed = [r.n for r in self.rounds if r.counted != "none" and r.speed_basis is None and r.seconds is not None]
        untimed_extras = [n for n, u in extras
                          if u.counted not in (None, "none") and u.speed_basis is None and u.seconds is not None]
        if untimed or untimed_extras:
            notes.append(tr(UNTIMED).format(rounds=self._timed_names(untimed, untimed_extras)))
        unended = [r.n for r in self.rounds if r.unended and r.seconds is not None]
        unended_extras = [n for n, u in extras if u.counted is not None and u.unended and u.seconds is not None]
        if unended or unended_extras:
            notes.append(tr(UNENDED).format(rounds=self._timed_names(unended, unended_extras)))
        by_result = [r.n for r in self.rounds if r.turns_result and r.turns is not None]
        by_result_extras = [n for n, u in extras if u.counted is not None and u.turns_result and u.turns is not None]
        if by_result or by_result_extras:
            notes.append(tr(TURNS_RESULT).format(rounds=self._timed_names(by_result, by_result_extras)))
        if self.waiting:
            notes.append(tr(WAITING))
        return '<ul class="meta">' + "".join(f"<li>{_e(n)}</li>" for n in notes) + "</ul>\n"

    @staticmethod
    def _timed_names(rounds: list[int], extras: list[str]) -> str:
        return facts._and(([_which(rounds)] if rounds else []) + extras)

    def hero(self, lang: str) -> str:
        """The tokens stat: the counted total, its input and output (what a unit leaves out is said under Time and
        tokens)."""
        tip = (tr(TOKENS_TIP), f"tip-tokens-{lang}")
        if not self.anything_counted():
            return _stat(tr(NOT_COUNTED), tr("tokens"), tip)
        new, cached, out = self.sums()
        return _stat(_n(new + cached + out), tr("tokens"), tip, [(tr("Input"), _input(new, cached)), (tr("Output"), _n(out))])


def _stat(value: str, label: str, tip: tuple[str, str], rows: list[tuple[str, str]] | None = None) -> str:
    """A headline number, its label with a "?" that opens the tip's text (on hover or focus: CSS alone, the CSP allows
    no script; its id, unique on the page, gives it to screen readers), and its details one per
    row."""
    dl = "<dl>" + "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in rows) + "</dl>" if rows else ""
    return f'<div class="v">{_e(value)}</div><div class="k">{_tipped(label, *tip)}</div>{dl}'


def _tipped(label: str, text: str, key: str) -> str:
    """A label and its "?", which never wraps away from the label's last word."""
    # shortcut: a label without spaces (a Chinese one) stays on one line; split at its last character if one outgrows its column
    head, space, last = label.rpartition(" ")
    return (f'{_e(head + space)}<span class="nb">{_e(last)}<span class="tip" tabindex="0" aria-describedby="{key}">?'
            f'<span class="box" id="{key}" role="tooltip">{_e(text)}</span></span></span>')


def _time(times: records.RunTime, rounds: str, lang: str, early: bool = False, fixing: float | None = None) -> str:
    """The time stat: the run time without its waiting, and under it the waiting and the total. `early`, before
    round 1: its own "?" text; `fixing`: the seconds of the AI's sessions then, when known, so the run time's two parts
    (the AI's and harmonify's own) show under it in whole minutes that add up to it; not for a run that waited, whose
    session times hold the pauses the run time leaves out."""
    label = tr(TIME_LABEL).format(rounds=rounds)
    tip = (tr(TIME_TIP_EARLY if early else TIME_TIP), f"tip-time-{lang}")
    total, waiting = times
    details = ([(tr("Waiting"), facts._wait(waiting)), (tr("Total time"), facts._duration(total))]
               if total is not None and waiting >= 1 else None)
    active = times.active
    if fixing is not None and active is not None and details is None and active >= fixing:
        details = [(tr(TIME_AI), facts._duration(fixing)),
                   (tr(TIME_OWN), facts._duration((round(active / 60) - round(fixing / 60)) * 60))]
    return _stat(tr(NOT_RECORDED) if active is None else facts._duration(active), label, tip, details)


def _input(new: int, cached: int) -> str:
    """All the input, its cached part in brackets when there is one."""
    return tr(INPUT_CACHED).format(input=_n(new + cached), cached=_n(cached)) if cached else _n(new)


def _rate(per_second: float) -> str:
    return f"{per_second:,.0f}"


def _connection(rounds: list[facts.Round]) -> str:
    """One Connection row per host the rounds connected to (a login switch changes it); a round whose measure failed
    is left out of the figures. Rounds recorded before harmonify measured it have no host: no row."""
    out = ""
    for host in dict.fromkeys(r.connect_host for r in rounds if r.connect_host):
        ms = [r.connect_ms for r in rounds if r.connect_host == host and r.connect_ms is not None]
        what = tr("The time to open a secure connection, through your proxy if you use one: it measures your network.")
        if not ms:
            text = tr("Couldn't be measured to {host} at the start of any round.").format(host=host)
        elif len(ms) == 1:
            text = tr("{ms} ms to {host} (1 round). {what}").format(ms=f"{ms[0]:,.0f}", host=host, what=what)
        else:
            text = tr("{ms} ms to {host} (median of {n} rounds, {low} to {high} ms). {what}").format(
                ms=f"{statistics.median(ms):,.0f}", host=host, n=len(ms), low=f"{min(ms):,.0f}", high=f"{max(ms):,.0f}",
                what=what)
        out += _kv(tr("Connection"), _e(text))
    return out


def _tool(item: facts.Round | facts.ListPass) -> str:
    """The AI tool that ran a round or pass, from its stream, else its run's AI: --ai may have switched it."""
    return "Codex" if item.codex else "Claude Code"


def _run_rows(rounds: list[facts.Round], info: facts.RunInfo,
              listed_cost: float | None = None, own: tuple[str, bool] | None = None,
              started: tuple[list[str], dict[str, list[str]]] | None = None, short: bool = False) -> str:
    """`own`: the customer's own AI service, as (its host, whether its model read harmonify's test picture): no cost
    at Anthropic's prices for it, and the AI row says what harmonify couldn't vouch for. `started`, before round 1:
    the models and each tool's versions from the run-start records, since no round names them; `short`: a
    pass in `listed_cost` wasn't fully counted, so the cost is a lower bound."""
    out = ""
    # api_key None (no init event): not known how the round was billed, so the sum is a lower bound
    paid = [r for r in rounds if r.api_key is True]
    if (paid or listed_cost is not None) and own is None:
        least = any(r.cost is None or r.counted != "full" for r in paid) or any(r.api_key is None for r in rounds) \
            or short
        cost = tr("at least {cost} at Anthropic's API prices." if least else "{cost} at Anthropic's API prices.").format(
            cost=f"${sum(r.cost or 0 for r in paid) + (listed_cost or 0):,.2f}")
        if sub := sum(r.api_key is False for r in rounds):
            cost += tr(" 1 round ran on your Claude subscription and isn't in it." if sub == 1 else
                       " {n} rounds ran on your Claude subscription and aren't in it.").format(n=sub)
        out += _kv(tr("Cost estimate"), _e(cost))
    models, versions = ([*started[0]], {tool: [*seen] for tool, seen in started[1].items()}) if started else ([], {})
    for r in rounds:
        models += [m for m in r.models if m not in models]
        seen = versions.setdefault(_tool(r), [])
        seen += [v for v in r.cc_versions if v not in seen]
    ai = [", ".join(models)] if models else []
    if info.effort:
        ai.append(tr("effort {v}").format(v=", ".join(info.effort)))
    ai += [f"{tool} " + ", ".join(seen) for tool, seen in versions.items() if seen]
    if own is not None:
        ai.append(tr("your own AI service at {host}. harmonify hasn't tested this model, so results may be weaker "
                     "than with Claude or GPT. It is billed by that service, if it charges per use.").format(host=own[0])
                  + ("" if own[1] else " " + tr("This model didn't read harmonify's test picture, so the app's screens "
                                                "weren't compared reliably with the original.")))
    if ai:
        out += _kv(tr("AI"), _e(", ".join(ai)))
    if info.tools:
        out += _kv(tr("HarmonyOS tools"), _e(" ".join(info.tools)))
    return out + _connection(rounds)


def _ended(m: Migration, features: bool = True) -> str:
    e = facts.ending(m)
    out = _kv(tr("Result"), _e(tr("Finished" if e.finished else "Not finished")))
    if e.why:
        out += _kv(tr("Why it ended"), _e(e.why))
    if e.final_build:
        out += _kv(tr("Final build"), _e(e.final_build[:1].upper() + e.final_build[1:] + tr(".")))
    out += _rows(list(filter(None, [facts.install_row(m), facts.features_row(m) if features else None,
                                    facts.pauses_row(m)])))
    if e.summary:  # last: written before harmonify's final check
        out += _kv(tr("The AI's own summary (written before harmonify's final check)"),
                   _ai_text(e.summary, finish.project_dir(m).name), cls="ai")
    return out


def _lines_row(label: str, ln: Lines, code: bool = True, cls: str = "") -> str:
    """A part's files, lines of code ("·" for a part with no code to count) and all its non-blank lines."""
    return _tr([_e(tr(label)), f"{ln.files:,}", f"{ln.code:,}" if code else "·", f"{ln.nonblank:,}"], cls)


def _clist(rows) -> str:
    """A compact two-column list of name and value."""
    return '<ul class="clist">' + "".join(f"<li><span>{_e(tr(k))}</span><span>{v}</span></li>" for k, v in rows) + \
        "</ul>\n"


def _sum(parts) -> Lines:
    out = Lines()
    for ln in parts:
        out.add(ln)
    return out


def _resources(rows: list[tuple[str, int, int, int, int]] | None) -> str:
    """The source's own colours, images, sizes and fonts against the migrated app's."""
    if not rows:
        return ""
    names = {"colour": "Colours", "image": "Images", "size": "Sizes", "font": "Fonts", "icon": "Icons"}
    body = "".join(_tr([_e(tr(names[kind])), *(f"{n:,}" for n in counts)]) for kind, *counts in rows)
    return (f"<h3>{_e(tr('The original app’s own resources'))}</h3>\n"
            + _table(["Kind", "The original uses", "The migrated app uses", "Closed with a reason", "Open"], body)
            + '<p class="meta">' + _e(tr(
                "Colours, images, sizes, fonts and icons the original app defines and uses. harmonify puts what it can "
                "convert into the new project under the same names before the AI starts. Open: the migrated app "
                "doesn't use it yet.")) + "</p>\n")


def _size(s: source_size.SourceSize) -> str:
    """One table: the app's code adds up to the headline, and every part to the number under it."""
    out = ""
    if not any(k != XML_LANGUAGE for k in s.languages):
        out += f"<p>{_e(tr('harmonify found no Kotlin, Java, C/C++, Swift or Objective-C files in the source.'))}</p>\n"
    rows = "".join(_lines_row(k, v) for k, v in s.languages.items())
    if s.libraries:
        rows += _lines_row("Library source", _sum(s.libraries.values()))
    rows += _lines_row("The app's code (the number at the top)", s.total, cls="total")
    parts = [("Tests", s.tests, True),
             ("Build scripts", s.build_scripts, True), ("Documentation", s.docs, False),
             ("Other text files", _sum(s.other.values()), False), ("Translations", s.translations, False),
             ("Store listing", s.store, False), ("Binary files", Lines(s.binary_files, nonblank=s.binary_files), False),
             ("Links", Lines(s.links, nonblank=s.links), False)]
    # a String Catalog's translations have lines but no file of their own: the catalog counts with the other text files
    rows += "".join(_lines_row(k, ln, code) for k, ln, code in parts if ln.files or ln.nonblank)
    every = s.everything
    rows += _tr([_e(tr("Lines the AI can read")), f"{every.files:,}", "", f"{every.nonblank:,}"], "total")
    out += _table(["Part", "Files", "Lines of code", "All lines"], rows)
    out += '<p class="meta">' + _e(tr(
        "Lines of code: lines that hold code, without blank or comment-only lines (the SEI physical count). All lines: "
        "every non-blank line, comments included, each binary file as one line, the way ghloc.dev counts. A dot is a "
        "part with no code to count. Resource XML counts once, in the default language. Known dependency and build "
        "output folders, such as Pods and node_modules, aren't counted.")) + "</p>\n"
    if s.libraries:
        libs = tr("; ").join(f"{k} ({_plural(v.files, 'file')}{tr(', ')}{_plural(v.nonblank, 'line')})"
                             for k, v in s.libraries.items())
        out += f'<p class="meta">{_e(tr("Library source the app builds from: {libs}").format(libs=libs))}</p>\n'
    kinds = sorted(s.other.items(), key=lambda kv: -kv[1].nonblank)
    if len(kinds) > 1:
        names = {"(none)": tr("no extension")}
        shown = tr("; ").join(f"{names.get(k, k)} ({_plural(ln.files, 'file')}{tr(', ')}{_plural(ln.nonblank, 'line')})"
                              for k, ln in kinds[:KINDS_SHOWN])
        if len(kinds) > KINDS_SHOWN:
            shown += tr(" and {n} more").format(n=len(kinds) - KINDS_SHOWN)
        out += f'<p class="meta">{_e(tr("Most of the other text files: {kinds}").format(kinds=shown))}</p>\n'
    if s.unparsed_catalogs:
        out += '<p class="meta">' + _e(tr("Other text files include the translations in {files}: harmonify "
                                       "couldn't tell them apart from the rest.").format(
            files=_plural(s.unparsed_catalogs, "string catalog"))) + "</p>\n"
    if s.unreadable_catalogs:
        out += '<p class="meta">' + _e(tr("{files} couldn't be read and aren't in these counts.").format(
            files=_plural(s.unreadable_catalogs, "string catalog"))) + "</p>\n"
    if s.binary_named:
        named = ", ".join(s.binary_named[:NAMED_SHOWN])
        if len(s.binary_named) > NAMED_SHOWN:
            named += tr(" and {n} more").format(n=len(s.binary_named) - NAMED_SHOWN)
        out += f'<p class="meta">{_e(tr("Prebuilt libraries among the files: {named}").format(named=named))}</p>\n'
    if s.resources:
        out += f"<h3>{_e(tr('Resources'))}</h3>\n" + _clist((k, f"{v:,}") for k, v in s.resources.items())
        if s.unparsed_values:
            out += '<p class="meta">' + _e(tr("{files} couldn't be read and aren't in these counts.").format(
                files=_plural(s.unparsed_values, "resource file"))) + "</p>\n"
    return out


def _changes(m) -> str:
    """Every change the build-fix agent made, whatever the outcome: per file, then the masked diff."""
    rows, diff = facts.build_fix_changes(m)
    if not rows:
        return ""
    platform = "iOS" if facts.ios(m) else "Android"
    out = f"<h3>{_e(tr('Changes the AI made to build your {platform} app').format(platform=platform))}</h3>\n<ul>" + \
        "".join(f"<li>{_e(f)}: {_e(tr('{a} lines added, {r} removed').format(a=a, r=r))}</li>" for f, a, r in rows) + \
        "</ul>\n"
    if diff.count("\n") <= DIFF_FOLDED:
        return out + (f'<pre>{_e(diff)}</pre>\n' if diff else "")
    # a long diff folded: it would bury the list above it and the rest of the page; it opens in place
    return out + (f'<details><summary><span class="mn">{_e(tr(DIFF))}</span></summary><div class="body">'
                  f'<pre>{_e(diff)}</pre></div></details>\n')


def _version() -> str:
    """harmonify's version; a copy run from its source folder (editable, never a release) says so."""
    try:
        dist = importlib.metadata.distribution("harmonify")
        version = dist.version
    except Exception:
        return "?"
    with contextlib.suppress(Exception):  # origin: its direct_url.json (PEP 610), None when there is none
        if getattr(getattr(dist.origin, "dir_info", None), "editable", False) is True:
            return tr(DEV_COPY).format(version=version)
    return channel.label(version, LANG.get())


def render(m: Migration) -> str:
    """The page: the report in the migration's language."""
    ai, memo, lang = facts.AI_ZH.set(facts.ai_translations(m)), facts.MEMO.set({}), language.report(m)
    try:
        body = _body(m, lang)
    finally:
        facts.AI_ZH.reset(ai)
        facts.MEMO.reset(memo)
    name, version = facts.identity(m)
    token = LANG.set(lang)
    try:
        title = tr("Migration report") + ("：" if lang == "zh" else ": ") + (f"{name} {version}" if version else name)
    finally:
        LANG.reset(token)
    return PAGE.substitute(title=_e(title), lang=LANGS[lang], bodies=body)


def ai_texts(m: Migration) -> list[str]:
    """Every text of the AI's the page shows, as the AI wrote it: what a Chinese page needs translated."""
    seen, memo = facts.SEEN.set([]), facts.MEMO.set({})
    try:
        _body(m, "en")
        return list(dict.fromkeys(facts.SEEN.get()))
    finally:
        facts.SEEN.reset(seen)
        facts.MEMO.reset(memo)


def _body(m: Migration, lang: str) -> str:
    """The report in `lang`, its own texts through facts.tr."""
    token, missed = LANG.set(lang), facts.MISSED.set([])  # type: ignore[arg-type]
    try:
        return _fill(m, lang)
    finally:
        LANG.reset(token)
        facts.MISSED.reset(missed)


def _fill(m: Migration, lang: str) -> str:
    rounds = facts.rounds(m)
    info = facts.run_info(m)
    name, version = facts.identity(m)
    size = facts.measure(m.work / "source")
    tools = {b.tool for b, _ in facts._backends(m)}  # several when --ai switched it
    tool = tools.pop() if len(tools) == 1 else tr("each AI tool")
    listed = facts.list_usage(m)  # the feature list's passes are part of the run
    built = facts.build_usage(m)  # and so are the build-fix rounds
    checked = facts.check_usage(m)  # and the code check
    translated = facts.translate_usage(m)  # and the translation of the AI's words for a Chinese report
    times, dates = facts.run_time(m), facts.dates(m)
    early = facts.before_rounds(m)  # the short report of a run that ended before round 1, in or after the build fix
    t = _Rounds(rounds, tool, listed, facts.pauses(m), built, checked, facts.ios(m), times.waiting, translated,
                facts.resort_usage(m), early=bool(early))  # and a fix's re-sort of old blocked reasons
    title = f"{name} {version}" if version else name
    passes = t.passes
    values = dict(
        lang=LANGS[lang],
        name=_e(title),
        platform=_e(tr("{platform} to HarmonyOS").format(
            platform=PLATFORMS.get(source_platform.recorded(m) or '', size.platform))
            + (f"{tr(', ')}{dates}" if dates else "")),
        # before round 1 a feature list, if one was made, has nothing tried: no score and no features to show
        score="" if early else _score(m), features="" if early else _features(m) + _fixed(m) + _follow_up(m),
        time=_time(times, _plural(len(rounds), "round"), lang, bool(early),
                   sum([built.seconds, *t.alone()]) if early and built.seconds is not None else None),
        tokens=t.hero(lang),
        lines=_stat(f"{size.total.code:,}", tr("lines of code in the source app"), (tr(LINES_TIP), f"tip-lines-{lang}"),
                    [(tr("Lines the AI can read"), _plural(size.everything.nonblank, "line"))]),
        steps=_steps(m, early),
        # nothing was migrated yet before round 1: no setup to speak of
        setup="" if early else (f'<section class="spec" id="{_setup_id()}"><h2>{_e(tr("Needs your setup"))}</h2><div>\n'
                                f'{_setup(facts.setup_rows(m))}</div></section>\n'),
        ended=_ended(m, features=not early),
        round_head=t.head(), round_rows=t.table(), round_notes=t.notes(),
        run_rows=_run_rows(rounds, info, None if all(u.cost is None for u in passes) else
                           sum(u.cost or 0 for u in passes), facts.own_service(m),
                           facts.early_ai(m) if early else None, bool(early and any(u.short for u in passes))),
        size=_size(size) + _resources(facts.resources(m)),
        data=_rows(facts.data_rows(m, facts.tool_use(m))),
        limits="".join(f"<p>{_code(line)}</p>\n" for line in facts.limits(m)) + _changes(m),
        footer=_footer(),
    )
    # the template's own texts in `lang` before it is filled: a value is never read as one
    body = Template(OWN_TEXT.sub(lambda g: html.escape(tr(g[1]), quote=False), BODY.template))
    return body.substitute(values, untranslated=_untranslated(m))  # last: the values above found the AI's words


CHIPS = {"works": ("ok", "Works"), "better": ("better", "Better"), "native": ("better", "HarmonyOS design"),
         "differs": ("bad", "Differs"), "code_differs": ("bad", "Code only: differs"),
         "code_matches": ("code", "Code only: matches"), "phone_and_code": ("code", "Phone and code"),
         "missing": ("bad", "Not migrated"),
         "nothing": ("na", "Nothing to migrate"), "code_native": ("code", "Code only: HarmonyOS design"),
         "partly": ("part", "Partly checked"), "not_checked": ("na", "Not checked"),
         "built": ("part", "Built, not checked"), "not_tried": ("na", "Not tried")}


def _chip(key: str) -> str:
    cls, label = CHIPS[key]
    return f'<span class="chip {cls}">{_e(tr(label))}</span>'


def _score(m: Migration) -> str:
    """The hero's row of numbers and the table under it; "" without a feature list."""
    figures, rows, line = facts.hero(m)
    if not figures and not line:
        return ""
    head = ("".join(f'<div class="fig {f.key}"><div class="pct">{_e(f.value)}</div><div class="lbl">'
                    f'{_tipped(f.label, tr(SCORE_TIPS[f.key]), f"tip-{f.key}-{LANG.get()}")}</div>'
                    f'<div class="sub">{_e(f.detail)}</div></div>' for f in figures)
            if figures else f'<div class="fig"><div class="pct none">{_e(tr("No test results"))}</div></div>')
    table = ('<table class="sum">' + "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in rows)
             + "</table>") if rows else ""
    line = f'<div class="line2">{_e(line)}</div>' if line else ""
    return f'<div class="score"><div class="figs">{head}</div>{table}{line}</div>\n'


def _cmp(rows: tuple[facts.Compared, ...], platform: str) -> str:
    """The comparison table: the original feature, what the original (from `platform`, "Android" or "iOS") does, on
    HarmonyOS."""
    body = "".join(
        f'<tr><td><div class="fn">{_e(r.name)}</div></td>'
        f'<td>{f"<div class=\"orig\">{_e(r.expected)}</div>" if r.expected else ""}'
        f'{f"<div class=\"hn\">{_e(r.android_note)}</div>" if r.android_note else ""}</td>'
        f'<td>{_chip(r.chip)}<div class="hn">{_e(r.note)}</div></td></tr>' for r in rows)
    heads = (tr("Feature"), tr("What the {platform} original does").format(platform=platform), tr("On HarmonyOS"))
    return (f'<table class="cmp"><thead><tr>{"".join(f"<th>{_e(h)}</th>" for h in heads)}</tr></thead>'
            f"<tbody>{body}</tbody></table>")


def _features(m: Migration) -> str:
    """The Features section: main features to open, the other features in groups, the trust line."""
    v = facts.features_view(m)
    if v is None:
        return ""
    platform = "iOS" if facts.ios(m) else "Android"
    out = f'<section class="spec"><h2>{_e(tr("Features"))}</h2><div>\n<p class="legend">{_e(v.legend)}</p>\n'
    if v.main:
        out += f"<h3>{_e(tr('Main features ({n})').format(n=len(v.main)))}</h3>" + "".join(
            f'<details><summary>{_chip(x.chip)}<span class="mn">{_e(x.name)}</span><span class="cnt">{_e(x.count)}'
            f'</span></summary><div class="body"><p class="src">{_e(x.source)}</p>{_cmp(x.rows, platform)}</div></details>'
            for x in v.main) + "\n"
    if v.groups:
        out += f"<h3>{_e(tr('Other features'))}</h3>" + "".join(
            f'<details><summary><span class="mn">{_e(label)}</span><span class="cnt">{len(rows)}</span></summary>'
            f'<div class="body">{_cmp(rows, platform)}</div></details>' for label, rows in v.groups) + "\n"
    if v.places:
        out += f'<p class="legend" style="margin-top:14px">{_e(v.places)}</p>\n' + "".join(
            f'<details><summary><span class="mn">{_e(text)}</span></summary><div class="body"><table class="cmp"><tbody>'
            + "".join(f'<tr><td><div class="fn">{_e(p.name)}</div>'
                      f'{f"<div class=\"hn\">&quot;{_e(p.label)}&quot;</div>" if p.label else ""}</td>'
                      f'<td><div class="hn">{_e(p.where)}</div></td><td><div class="hn">{_e(p.code)}</div></td></tr>'
                      for p in places) + "</tbody></table></div></details>" for text, places in v.place_lists) + "\n"
    if v.trust:
        out += f'<p class="legend" style="margin-top:14px">{_e(v.trust)}</p>\n'
    return out + "</div></section>\n"


def _fixed(m: Migration) -> str:
    """The fix run's section (the automatic fix): what it closed, left open, skipped and changed."""
    if not (lists := facts.fix_view(m)):
        return ""
    platform = "iOS" if facts.ios(m) else "Android"
    return (f'<section class="spec"><h2>{_e(tr("Fix run"))}</h2><div>\n' + "".join(
        f'<details><summary><span class="mn">{_e(label)}</span></summary><div class="body">{_cmp(rows, platform)}'
        f'</div></details>' for label, rows in lists) + "\n</div></section>\n")


def _follow_up(m: Migration) -> str:
    """The Follow-up section: what the interactive fix mode did, one dated block per sitting. Its time and
    tokens are its own: the migration's totals above don't hold them."""
    sittings = facts.follow_up(m)
    if not sittings:
        return ""
    out = (f'<section class="spec" id="follow-up"><h2>{_e(tr("Follow-up"))}</h2><div>\n'
           f'<p class="legend">{_e(tr(FOLLOW_UP_LEGEND))}</p>\n')
    heads = (tr("Issue"), tr("Raised by, and what was agreed"), tr("Result"))
    for s in sittings:
        used = tr("{n} issues, {time} of AI work, {tokens} tokens").format(
            n=len(s.issues), time=facts._duration(s.seconds), tokens=f"{s.tokens:,}")
        if s.check_tokens:
            used += tr("; the code check after it: {time}, {tokens} tokens").format(
                time=facts._duration(s.check_seconds), tokens=f"{s.check_tokens:,}")
        body = "".join(
            f'<tr><td><div class="fn">{_e(i.name)}</div></td>'
            f'<td><div class="orig">{_e(i.by)}</div>{f"<div class=\"hn\">{_e(i.agreed)}</div>" if i.agreed else ""}</td>'
            f'<td><span class="chip {i.chip[0]}">{_e(tr(i.chip[1]))}</span><div class="hn">{_e(i.note)}</div></td></tr>'
            for i in s.issues)
        out += (f'<details open><summary><span class="mn">{_e(s.day)}</span><span class="cnt">{_e(used)}</span></summary>'
                f'<div class="body"><table class="cmp"><thead><tr>{"".join(f"<th>{_e(h)}</th>" for h in heads)}'
                f'</tr></thead><tbody>{body}</tbody></table></div></details>\n')
    return out + "</div></section>\n"


FOLLOW_UP_LEGEND = ("What was worked on after the migration, in harmonify's interactive mode: you asked for each step, "
                    "and the AI planned, fixed and checked on the phone. Its time and tokens are counted here, not in "
                    "the migration's totals.")


def _footer() -> str:
    """harmonify's version, when the report was made, and the zone every time in it is in."""
    now = datetime.now().astimezone()
    zone = now.strftime("%z")
    day = f"{now.year}年{now.month}月{now.day}日" if LANG.get() == "zh" else \
        f"{facts.MONTHS[now.month - 1]} {now.day}, {now.year}"
    return _e(tr("Made by harmonify {version} on {day} at {time}. All times are in UTC{zone}.").format(
        version=_version(), day=day, time=f"{now:%H:%M}", zone=f"{zone[:3]}:{zone[3:5]}"))


def _setup_id() -> str:
    """The Needs your setup section's id: one per copy, so the link in each copy leads to its own."""
    return "setup" if LANG.get() == "en" else "setup-zh"


def _untranslated(m: Migration) -> str:
    """The Chinese page's note when some of the AI's own words have no Chinese yet (facts.ai_text); never when the AI
    wrote them in Chinese itself."""
    if LANG.get() != "zh" or not facts.MISSED.get() or not language.translated(m):
        return ""
    return f'<p class="untranslated">{_e(tr(UNTRANSLATED))}</p>\n'


def _steps(m: Migration, early: str = "") -> str:
    """What to do next: try the app when harmonify installed it, add what it needs, change and reinstall it with
    `harmonify install`, per OS. `early` (facts.before_rounds): the one step of a run that ended before round 1, to
    continue it."""
    project = _e(str(finish.project_dir(m)))
    name = migrations.continue_command(m.folder).removeprefix("harmonify migrate ")
    # the report is read later, in any shell, not only the one that made it: one form all of them read back,
    # else one for each (bash's $'...' form, for a name that isn't UTF-8, stays as it is)
    forms = {"": name} if name.startswith("$'") else \
        system_host.shell_forms([m.folder.name], ("powershell", "cmd", "posix"))

    def typed(verb: str) -> str:
        return f"<code>harmonify {verb} {_e(forms[''])}</code>" if "" in forms else _e(tr(
            "{powershell} in PowerShell, {cmd} in cmd.exe or {posix} in Git Bash")).format(
            **{shell: f"<code>harmonify {verb} {_e(line)}</code>" for shell, line in forms.items()})

    built = facts._record(m).get("android_build")
    if early:  # a reopened build is copied again at its start: the AI's changes so far don't go on with it
        fresh = isinstance(built, dict) and bool(built.get("reopen"))
        step = _e(tr(STEP_BUILDING if early == "building" and not fresh else STEP_BUILT)).format(
            platform="iOS" if facts.ios(m) else "Android", command=typed("migrate"))
        return f"\n  <li>{step}</li>"
    command = typed("install")
    steps = [_e(tr("Try the app on your HarmonyOS phone; harmonify installed it."))] \
        if facts._final_install(facts._read(m)).get("ok") is True else []
    steps.append(_e(tr("Add what the app needs from you; see {link}.")).format(
        link=f'<a href="#{_setup_id()}">{_e(tr("Needs your setup"))}</a>'))
    if sys.platform == "win32":
        steps.append(_e(tr("To change it: open {project} in DevEco Studio, then reinstall it with {command}.")).format(
            project=f"<code>{project}</code>", command=command))
    else:
        steps.append(_e(tr("To change it: edit {project} in any editor, then run {command}.")).format(
            project=f"<code>{project}</code>", command=command))
    if project_signing.written(m):  # what harmonify did, never "ready to run" (the final build may have failed)
        steps.append(_e(tr("Your signing files are set up in the project, so DevEco Studio on this computer needs no "
                           "signing step. Someone you send the project to adds their own.")))
    if kept := own_project.kept_signing(m):  # never only in a log
        steps.append(_e(tr("harmonify couldn't put your own signing settings back into the project's "
                           "build-profile.json5 after the fix. They are kept in {file}, beside the project: copy them "
                           "back by hand.")).format(file=f"<code>{_e(kept)}</code>"))
    return "".join(f"\n  <li>{step}</li>" for step in steps)


def write(m: Migration) -> Path:
    """The migration's MIGRATION-REPORT.html, through a temp file in its folder moved into place (a link planted there
    is replaced, never followed)."""
    data = masking.active().text(render(m)).encode("utf-8", errors="replace")  # an odd file name never stops it
    for stale in m.folder.glob(".report-*.tmp"):  # left by a write killed midway; another rebuild's (they take the
        with contextlib.suppress(OSError):  # run lock shared) lives for seconds. A folder of that name: not ours
            if time.time() - stale.lstat().st_mtime > STALE:
                stale.unlink()
    fd, tmp = tempfile.mkstemp(dir=m.folder, prefix=".report-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        files.replace(tmp, m.report)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return m.report
