"""harmonify's own run records: <migration>/harmonify-data/records/run.jsonl, one JSON object per line, each with "t"
(UTC) and "type". Written only by harmonify's process (the agent loop); the report reads them. Reading skips lines it
can't parse."""

from __future__ import annotations

import calendar
import json
import logging
import math
import os
import re
import stat
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from harmonify import masking
from harmonify.migration.app_identity import template_values_left
from harmonify.migration.layout import Migration
from harmonify.system import files
from harmonify.system.files import fsync_dir
from harmonify.system.processes import _say

RECORDS = "run.jsonl"
ROUND = re.compile(r"(\d+)\.jsonl")
BUILD_STREAM = re.compile(r"build-(\d+)\.jsonl")


def utc(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def seconds(t: object) -> float:
    """A record's "t" as seconds since the epoch; -inf when it isn't one."""
    try:
        return calendar.timegm(time.strptime(str(t), "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, OverflowError):
        return -math.inf


def _masked(v: object, mask: masking.Mask) -> object:
    if isinstance(v, str):
        return mask.text(v)
    if isinstance(v, (list, tuple)):
        return [_masked(x, mask) for x in v]
    if isinstance(v, dict):
        return {k: _masked(x, mask) for k, x in v.items()}
    return v


def append(m: Migration, type: str, *, sync: bool = False, **fields: object) -> None:
    """Never raises: a record write can't fail a round or the stop. `sync`: fsynced (run-start, run-end), so a power
    loss can't drop the record of a run's start or end, which the migration's state is read from. Every text in it
    is masked (harmonify.masking)."""
    append_to(m, RECORDS, type, sync=sync, **fields)


def append_to(m: Migration, file: str, type: str, *, sync: bool = False, **fields: object) -> bool:
    """`append` to another records file (issues.jsonl); whether the record was written."""
    try:
        line = json.dumps({"t": utc(), "type": type, **_masked(fields, masking.active())}) + "\n"  # type: ignore[dict-item]
        new = sync and not os.path.lexists(m.records / file)
        # a link planted here is refused, never followed; open() closes the fd if it fails after it
        with open(m.records / file, "a", encoding="utf-8",
                  opener=lambda p, fl: files.open_in(m.records, file, fl)) as f:
            f.write(line)
            if sync:
                f.flush()
                os.fsync(f.fileno())
        if new:  # the file's own entry too: the first run-start
            fsync_dir(m.records)
    except Exception as e:
        _say(f"couldn't write a run record ({type}): {e!r}")
        return False
    return True


def read(m: Migration, name: str = RECORDS) -> list[dict]:
    """A records file's objects (run.jsonl by default); missing or unreadable: none."""
    try:
        text = (m.records / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


FINISHED = ("done", "no-progress", "final-build-failed")  # finish.ENDINGS, which imports this module


def without_follow_up(recs: list[dict]) -> list[dict]:
    """`recs` without the time of the interactive fix mode's sittings (from its `fix` record to the finished run's end
    after it): a migration's own time, pauses and dates stay what they were, however long a customer sat
    with their issues. What a sitting found (a final build, an install, the code check) stays."""
    out, sitting = [], False
    for r in recs:
        if r.get("type") == "fix":
            sitting = r.get("interactive") is True
        if not (sitting and r.get("type") in ("run-start", "run-end", "round", "session-start", "pause", "resume")):
            out.append(r)
        if r.get("type") == "run-end" and r.get("reason") in FINISHED:
            sitting = False
    return out


def round_streams(sessions: Path) -> list[tuple[int, Path]]:
    """The rounds' streams (<n>.jsonl), by number; never run.jsonl. An unreadable folder has none: never raises."""
    try:
        return sorted((int(m[1]), p) for p in sessions.iterdir() if (m := ROUND.fullmatch(p.name)))
    except OSError:
        return []


def build_streams(sessions: Path) -> list[tuple[int, Path]]:
    """The build-fix rounds' streams (build-<n>.jsonl), by number. An unreadable or missing folder has none."""
    try:
        return sorted((int(m[1]), p) for p in sessions.iterdir() if (m := BUILD_STREAM.fullmatch(p.name)))
    except OSError:
        return []


def usage_name(stream: Path) -> str:
    """The name of the token counts file Codex's rounds keep beside `stream` (<stem>.usage.json): never read as a
    round's, a list pass's or a build-fix round's stream."""
    return stream.stem + ".usage.json"


def last_round(m: Migration) -> int:
    streams = round_streams(m.sessions)
    return streams[-1][0] if streams else 0


def devices(runs: list[dict]) -> dict:
    """The last run's run-start, its devices replaced by the last `resume` that names them (a pause switched a
    phone): what status, the screen and the end screen show as the run's phones."""
    starts = [i for i, r in enumerate(runs) if r.get("type") == "run-start"]
    if not starts:
        return {}
    start = dict(runs[starts[-1]])
    for r in runs[starts[-1]:]:
        if r.get("type") == "resume" and "hm_serial" in r:
            start |= {"hm_serial": r.get("hm_serial"), "source": r.get("source")}
        elif r.get("type") == "original-app" and r.get("simulator") is True:  # started after the run-start
            start["source"] = "simulator"
        elif r.get("type") == "original-app" and r.get("iphone") is True:  # the customer's own
            start["source"] = "iphone"
    return start


def is_done(m: Migration) -> bool:
    """JOURNAL.md's first word is DONE and the app has its own name and version. Only reads; unreadable → False."""
    return journal_says_done(journal(m.work)) and not template_values_left(m.work / "migrated")


def round_seconds(runs: list[dict]) -> float:
    """The time of the rounds in `runs` (run.jsonl's records); a round without readable times counts nothing."""
    seconds = 0.0
    for r in runs:
        if r.get("type") == "round":
            try:
                start, end = (datetime.strptime(str(r[k]), "%Y-%m-%dT%H:%M:%SZ") for k in ("start", "end"))
            except (KeyError, ValueError):
                continue
            seconds += max((end - start).total_seconds(), 0)
    return seconds


def with_unended(m: Migration, recs: list[dict]) -> list[dict]:
    """`recs` with an end record made up, right after its `session-start`, for each session that has none (harmonify
    was closed during it): of the start's `kind` (the end record's type) and its fields, from the start to its
    stream's last change (streams are written a line at a time), never past the next run's start (a folder copied or
    restored without its file times), marked `unended`. Never written to run.jsonl."""
    ended = {(r.get("type"), r.get("stream")) for r in recs if r.get("type") != "session-start"}
    out, cap = [], math.inf
    caps = []  # the next run's start after each record
    for r in reversed(recs):
        caps.append(cap)
        if r.get("type") == "run-start" and (t := seconds(r.get("t"))) > -math.inf:
            cap = t
    for r, cap in zip(recs, reversed(caps)):
        out.append(r)
        kind, stream = r.get("kind"), r.get("stream")
        if (r.get("type") != "session-start" or not isinstance(kind, str) or not isinstance(stream, str)
                or Path(stream).name != stream or (kind, stream) in ended or (a := seconds(r.get("t"))) == -math.inf):
            continue
        try:
            last = os.stat(m.sessions / stream).st_mtime
        except (OSError, ValueError):
            last = a
        end = utc(max(a, min(last, cap)))
        out.append({k: v for k, v in r.items() if k != "kind"} | {"type": kind, "t": end, "start": r["t"], "end": end,
                                                                  "unended": True})
    return out


def open_session(m: Migration, recs: list[dict]) -> dict | None:
    """The newest run's session that has started and not ended, as `with_unended` makes its end up (the start's
    fields: its stream); None without one."""
    last = max((i for i, r in enumerate(recs) if r.get("type") == "run-start"), default=-1)
    return next((r for r in reversed(with_unended(m, recs[last + 1:])) if r.get("unended")), None)


def _runs(recs: list[dict], now: float | None = None) -> list[tuple[list[dict], float, float, bool]]:
    """Each run's records, start, end and whether it recorded its end; a run with none ends at its latest record (with
    `with_unended`'s: its sessions' last activity), or `now` for the last run (the live screen). Wall clock, the
    records' "t" (to the second): a computer that slept counts the time that passed, as a pause does."""
    runs: list[list[dict]] = []
    for r in recs:
        if r.get("type") == "run-start":
            runs.append([r])
        elif runs:
            runs[-1].append(r)
    out = []
    for i, run in enumerate(runs):
        end = next((r for r in run if r.get("type") == "run-end"), None)
        b = seconds(end.get("t")) if end is not None else now if now is not None and i == len(runs) - 1 else \
            max(seconds(r.get("t")) for r in run)
        if (a := seconds(run[0].get("t"))) > -math.inf and b > -math.inf:
            out.append((run, a, b, end is not None))
    return out


def run_spans(recs: list[dict], now: float | None = None) -> list[tuple[float, float, bool]]:
    """Each run's start, end (seconds since the epoch) and whether it recorded its end (`_runs`). A clock set back
    past the start leaves a zero-length span."""
    return [(a, max(a, b), ended) for _, a, b, ended in _runs(recs, now)]


def _wall_seconds(recs: list[dict]) -> float | None:
    spans = run_spans(recs)
    return sum(b - a for a, b, _ in spans) if spans else None


def pause_spans(recs: list[dict], now: float | None = None) -> list[tuple[dict, float, float]]:
    """Each `pause` record, its start and its end: its own resume (same id; pauses nest), else its run's end (the
    run ended during it, `_runs`). Never outside its run: a clock set back mid-run can stamp one before the run's
    start."""
    out = []
    for run, start, end, _ in _runs(recs, now):
        for i, r in enumerate(run):
            if r.get("type") == "pause" and (t := seconds(r.get("t"))) > -math.inf:
                a = max(t, start)
                b = next((seconds(x.get("t")) for x in run[i + 1:] if x.get("type") == "resume"
                          and x.get("id") == r.get("id")), end)
                out.append((r, a, max(a, min(b, end))))
    return out


def waiting_seconds(recs: list[dict], since: float = -math.inf, now: float | None = None) -> float:
    """The runs' waiting: every pause (a usage limit, the network or the AI service away, a phone, a PIN, an answer)
    from its start to its end (`pause_spans`), nested ones counted once, only from `since` on. Part of the run time,
    on its clock."""
    total, until = 0.0, -math.inf
    for _, a, b in sorted(pause_spans(recs, now), key=lambda s: s[1]):
        if b > (a := max(a, since, until)):
            total, until = total + b - a, b
    return total


class RunTime(NamedTuple):
    total: float | None
    waiting: float

    @property
    def active(self) -> float | None:
        return None if self.total is None else self.total - self.waiting


def run_time(recs: list[dict]) -> RunTime:
    """The time of the recorded runs and the pauses within them. Pass records through `with_unended` first."""
    return RunTime(_wall_seconds(recs), waiting_seconds(recs))


JOURNAL_MAX = 8 << 20  # bytes: JOURNAL.md over this is never read whole (a sparse 4 GiB file would cost 8 GB)
_warned_size = -1  # the over-cap size last logged: the live screen reads JOURNAL.md every few seconds


def journal(work: Path) -> list[str]:
    """JOURNAL.md's lines; [] when it is missing, unreadable, not a regular file (opened without blocking: a FIFO the
    AI made can't hang the run) or over JOURNAL_MAX (so never DONE)."""
    try:
        fd = os.open(work / "JOURNAL.md", os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
                     | getattr(os, "O_BINARY", 0))
    except OSError:
        return []
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > JOURNAL_MAX:
            global _warned_size
            if stat.S_ISREG(st.st_mode) and st.st_size != _warned_size:
                _warned_size = st.st_size
                logging.getLogger("harmonify.loop").warning(f"JOURNAL.md is {st.st_size} bytes, over {JOURNAL_MAX}: not read")
            return []
        with os.fdopen(os.dup(fd), "rb") as f:
            data = f.read(JOURNAL_MAX + 1)  # it may have grown since the fstat
        return [] if len(data) > JOURNAL_MAX else data.decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    finally:
        os.close(fd)


def journal_says_done(lines: list[str]) -> bool:
    return bool(lines and re.match(r"DONE\b", lines[0]))  # DONE as the first word, whatever follows it
