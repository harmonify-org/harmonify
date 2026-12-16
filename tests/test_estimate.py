import time

import pytest

from harmonify.cli import migrations
from harmonify.messages import t
from harmonify.migration import estimate, features, records

NOW = 1_800_000_000.0


def _list(closed, todo, settled=True, origin="list", blocked=()):
    """A feature list with one row closed at each of `closed` (minutes before NOW), a row blocked for each of
    `blocked` (the same) and `todo` rows still open."""
    d = features.empty()
    ids = [features.add(d, f"row {i}", origin, 1) for i in range(len(closed) + len(blocked) + todo)]
    for n, (i, ago) in enumerate(zip(ids, [*closed, *blocked])):
        if n < len(closed):
            features.verdict(d, [i], "works", "", {}, 1)
        else:
            features.verdict(d, [i], "blocked", "account: no test account", {}, 1)
        d["rows"][n]["verdicts"][-1]["t"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(NOW - ago * 60))
    for p in features.PASSES:
        d["list"][p]["state"] = "done" if settled else "running"
    return d


def _recs(*events):
    """A run started 3 hours before NOW, with (type, minutes before NOW) records after it."""
    return [{"type": "run-start", "t": records.utc(NOW - 180 * 60)},
            *({"type": kind, "id": "p", "t": records.utc(NOW - ago * 60)} for kind, ago in events)]


EVERY_2_MIN = [m for m in range(1, 120, 2)]  # 60 rows, one every 2 minutes over the last 2 hours


@pytest.mark.parametrize("data, recs, minutes, rough", [
    # 30 rows to do at one row every 2 minutes: an hour, and the 5 minutes of the steps after the rounds
    (_list(EVERY_2_MIN, 30), _recs(), 65, False),
    # the same pace with a 60 minute wait in the middle: the wait is no part of the pace
    (_list([m if m < 30 else m + 60 for m in EVERY_2_MIN[:45]], 30), _recs(("pause", 90), ("resume", 30)), 65, False),
    # under a fifth of the rows closed: rough
    (_list(EVERY_2_MIN, 300), _recs(), 605, True),
    # no row of the independent list: the AI's own count is rough
    (_list(EVERY_2_MIN, 30, origin="ai"), _recs(), 65, True),
    # a fix run (--fix) 30 minutes in, a row every 2 minutes: its own pace, not the slow one of the run before it
    (_list([*range(1, 30, 2), *range(35, 170, 10)], 30), _recs(("fix", 30)), 65, False),
    # no row closed yet: 40 rows at the typical pace of a row every 90 seconds
    (_list([], 40), _recs(), 65, True),
    # a fix run with no row closed in it yet: the same, whatever the run before it closed
    (_list([m for m in range(31, 120, 2)], 30), _recs(("fix", 30)), 50, True),
    # nothing left to do: the steps after the rounds
    (_list(EVERY_2_MIN, 0), _recs(), 5, False),
])
def test_time_left_follows_the_pace_of_closed_rows(data, recs, minutes, rough):
    left = estimate.left(data, recs, NOW)
    # the typical pace keeps its part in the pace, so a worked example is met to a fifth
    assert left is not None and left.rough == rough and left.seconds / 60 == pytest.approx(minutes, rel=0.2)


def test_time_left_moves_with_the_newer_pace_but_never_jumps():
    steady = estimate.left(_list(EVERY_2_MIN, 30), _recs(), NOW)
    # 10 minutes with no row closed: a little longer, never hours, and the label stays
    stalled = estimate.left(_list(EVERY_2_MIN[5:], 30), _recs(), NOW)
    assert steady.seconds < stalled.seconds < steady.seconds + 30 * 60 and not stalled.rough
    # and an hour with none still says a time
    assert estimate.left(_list([m for m in range(60, 120, 2)], 30), _recs(), NOW).seconds > stalled.seconds
    # 100 rows blocked in one go a minute ago (one decision, not 100 rows of work) leave the pace as it was
    together = estimate.left(_list(EVERY_2_MIN, 30, blocked=[1] * 100), _recs(), NOW)
    assert together.seconds == pytest.approx(steady.seconds, rel=0.2)
    # the first rows closed start the clock: 12 closed together, and nothing else yet, is no pace to read
    assert estimate.left(_list([1] * 12, 40), _recs(), NOW).seconds == pytest.approx(65 * 60, rel=0.2)
    # the pace changed: fast two hours ago, then one row every 4 minutes for the last 40: the newer pace counts more
    slower = estimate.left(_list([*range(2, 40, 4), *(100 + m / 10 for m in range(200))], 30), _recs(), NOW)
    assert slower.seconds > steady.seconds


@pytest.mark.parametrize("data, recs", [
    (_list(EVERY_2_MIN, 30, settled=False), _recs()),  # the feature list isn't built: rows are still to come
    (features.empty(), _recs()),
])
def test_no_time_left_without_enough_to_go_on(data, recs):
    assert estimate.left(data, recs, NOW) is None


@pytest.mark.parametrize("seconds, rough, want", [  # rounded, never to the minute
    (4 * 60, False, t("left.soon")), (38 * 60, False, t("left.about", time=t("time.min", n=40))),
    (100 * 60, False, t("left.about", time=t("time.h", h="1.5"))),
    (5.4 * 3600, True, t("left.rough", time=t("time.h", h="5"))),
])
def test_time_left_is_said_rounded(seconds, rough, want):
    assert migrations.left_text(estimate.Left(seconds, rough)) == want
    assert migrations.left_text(None) == t("left.unknown")
