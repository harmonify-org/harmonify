"""How long a running migration still has, from harmonify's own facts only (rows left and this run's pace), never the
agent's words. Measured on 20 migrations of 8 apps: newer closes count more, and a typical 90 s per row steadies the
pace while few rows are closed (a pace from a few closes swung 5x). Within 2x about 9 times in 10, so shown rounded."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from harmonify.migration import features, records
from harmonify.migration.layout import Migration

TYPICAL = 90  # seconds a row took on the measured migrations
LIKE = 15  # the rows the typical pace counts as beside this migration's own, less by the share of rows closed
FADE = 5  # a close counts 1/e as much when it is 1/FADE of the closing history old,
SHORTEST = 20 * 60  # and never younger than this many seconds
SHARE = 5  # the estimate is rough until 1/SHARE of the rows are closed (rows blocked together as one)
END = 5 * 60  # the final build, install, code check and report: 0.2 to 4.8 minutes on the measured migrations


@dataclass(frozen=True)
class Left:
    seconds: float
    rough: bool  # few rows are closed yet, or the rows are the AI's own count


def _working(recs: list[dict], now: float) -> list[tuple[float, float]]:
    """The spans harmonify ran and didn't wait in: the runs, without their pauses."""
    waits = sorted((a, b) for _, a, b in records.pause_spans(recs, now))
    out = []
    for a, b, _ in records.run_spans(recs, now):
        for wait, back in waits:
            if a < back and wait < b:
                if wait > a:
                    out.append((a, wait))
                a = max(a, back)
        if b > a:
            out.append((a, b))
    return out


def left(data: dict, recs: list[dict], now: float) -> Left | None:
    """The time left for the feature list `data` and the run records `recs` (records.with_unended's); None while
    the list isn't built."""
    counts = features.counts(data)
    if counts is None or not features.settled(data):
        return None
    rough = not any(r.get("origin") in features.SCORED for r in data["rows"])
    todo = counts[2] + counts[3]
    if not todo:
        return Left(END, rough)
    # a fix run reads only its own pace: the rows it reopened were the earlier runs' closes
    since = next((records.seconds(r.get("t")) for r in reversed(recs) if r.get("type") == "fix"), -math.inf)
    spans = [(max(a, since), b) for a, b in _working(recs, now) if b > since]

    def worked(t: float) -> float:
        return sum(max(min(t, b) - a, 0) for a, b in spans)

    at = worked(now)
    closed = [worked(t) for t in features.closed_at(data) if t >= since]
    # the first rows closed start the clock: the time before them is the app's first build, not a pace
    history = max(at - (first := min(closed, default=at)), 0)
    fade = max(SHORTEST, history / FADE)
    rows = sum(math.exp(min(t - at, 0) / fade) for t in closed if t > first)
    like = LIKE * todo / (todo + len(closed))
    pace = (like * TYPICAL + fade * -math.expm1(-history / fade)) / (like + rows)
    return Left(todo * pace + END, rough or len(closed) * SHARE < len(closed) + todo)


def of(m: Migration, recs: list[dict] | None = None) -> Left | None:
    """`left` for the migration as it is now (`recs`: its run records, when already read); an unreadable list: None."""
    try:
        data = features.load(m.data)
    except OSError:
        return None
    return left(data, records.with_unended(m, records.read(m) if recs is None else recs), time.time())
