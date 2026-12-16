from types import SimpleNamespace

from harmonify.migration.stall import NETWORK_STALL, NOTICE_GAP, PROBE_AGAIN, PROBE_EVERY, StallCheck


class Fake:
    """A stream, a clock and a probe a test sets by hand; the probe records the time of every call."""

    def __init__(self) -> None:
        self.now, self.up, self.probes = 0.0, True, []
        self.s = SimpleNamespace(quiet_since=0.0, notice_last=None)
        self.check = StallCheck(self.s, self.reach, lambda: self.now)  # type: ignore[arg-type]

    def reach(self) -> bool:
        self.probes.append(self.now)
        return self.up

    def at(self, t: float, notices: float | None = None) -> str:
        """Asks the check at every second up to t; with `notices`, a network notice every that many seconds."""
        while self.now < t:
            self.now += 1
            if notices and self.now % notices == 0:
                self.s.notice_last = self.now
            out = self.check()
        return out


def test_a_healthy_quiet_round_is_never_ended():
    f = Fake()
    assert f.at(NETWORK_STALL - 1) == "" and f.probes == []

    f = Fake()
    f.s.notice_last = 1.0
    assert all(f.at(t) == "" for t in range(1, 202))

    f = Fake()
    assert all(f.at(t) == "" for t in range(1, 601))
    assert 0 < len(f.probes) <= 600 / PROBE_EVERY + 1

    f = Fake()
    f.up = False
    assert f.at(NETWORK_STALL) == ""
    f.up = True
    assert f.at(NETWORK_STALL + PROBE_AGAIN) == "" and f.check.down is False

    f = Fake()
    f.now = 1000.0  # sleep and wake: no step in between
    assert f.check() == "" and f.probes == [1000.0]


def test_two_failed_probes_say_network_and_notices_after_the_host_is_back_say_retrying():
    gap = NOTICE_GAP / 3
    f = Fake()
    f.s.notice_last = 0.0
    f.up = False
    assert f.at(NETWORK_STALL, gap) == ""  # one failed probe
    assert f.at(NETWORK_STALL + PROBE_AGAIN, gap) == "network"
    assert f.at(NETWORK_STALL + PROBE_AGAIN + 1, gap) == "network"  # level-triggered

    f.up = True
    back = NETWORK_STALL + 2 * PROBE_AGAIN
    assert f.at(back, gap) == "" and f.check.back_since == back
    assert all(f.at(t, gap) == "" for t in range(back + 1, back + NETWORK_STALL))
    assert f.at(back + NETWORK_STALL, gap) == "retrying"

    # a failed probe in that window starts the 180 s again, and the host is no longer back
    f = Fake()
    f.s.notice_last = 0.0
    f.up = False
    f.at(back - 1, gap)
    f.up = True
    f.at(back + 2 * PROBE_EVERY, gap)
    f.up = False
    probed = int(f.probes[-1]) + PROBE_EVERY
    assert f.at(probed, gap) == "network" and f.check.back_since is None
    f.up = True
    again = probed + PROBE_AGAIN
    assert f.at(again, gap) == ""
    assert all(f.at(t, gap) == "" for t in range(again + 1, again + NETWORK_STALL))
    assert f.at(again + NETWORK_STALL, gap) == "retrying"

    # the host back with notices still coming (the latest within NOTICE_GAP) for under 180 s, then none: never retrying
    f = Fake()
    f.s.notice_last = 0.0
    f.up = False
    f.at(back - 1, gap)
    f.up = True
    f.at(back + NETWORK_STALL - NOTICE_GAP - 1, gap)
    assert all(f.at(t) != "retrying" for t in range(int(f.now) + 1, int(f.now) + 1000))

    # a progress line clears it all
    f.s.quiet_since, f.s.notice_last = f.now, None
    assert f.check() == ""
    assert (f.check.down, f.check.back_since) == (False, None)
