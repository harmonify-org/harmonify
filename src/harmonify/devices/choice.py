"""How harmonify chooses the device an app runs on, one model for every platform: the app's needs (each platform reads
its own: an iOS app's Info.plist, an Android app's manifest), the devices this computer can run or has connected, a
fixed order of those that fit (the platform's rank: the same lists always give the same choice), and a check once
one has started. One that fails its check gives way to the next; when none passes, the error names each one tried
and the device's own reason."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from typing import TypeVar

from harmonify import config

C = TypeVar("C")
R = TypeVar("R")
TRIES = 3  # devices started at most: each start takes a minute or more, and a cause shared by all repeats on each
NEXT = (config.ConfigError, OSError, subprocess.SubprocessError)  # first_started's default: any failure tries the next


class Unfit(config.ConfigError):
    """A start's failure the next candidate may not have (it ended while booting, it failed its check): raised by a
    start whose other errors end the trying (first_started's `next_on`)."""


def fitting_first(candidates: Sequence[C], lacks: Callable[[C], list[str]]) -> list[tuple[C, list[str]]]:
    """Each candidate with what it lacks for the app (`lacks`: the platform's check of the app's needs against it),
    those that lack nothing first, the platform's order kept among equals."""
    return sorted(((c, lacks(c)) for c in candidates), key=lambda found: bool(found[1]))


def first_started(ranked: Sequence[C], start: Callable[[C], R], name: Callable[[C], str], tries: int = TRIES,
                  next_on: tuple[type[BaseException], ...] = NEXT) -> R:
    """start()'s result for the first of `ranked` (best first, never empty) that starts and passes its check; start()
    undoes its own half-started device before it raises. A failure in `next_on` tries the next; any other is raised
    as it is. ConfigError naming each tried and why when none starts. A start that timed out tries no other: the
    tool itself is stuck, and each wait is minutes."""
    failed = []
    for c in ranked[:tries]:
        try:
            return start(c)
        except subprocess.TimeoutExpired as e:
            failed.append(f"{name(c)}: no answer within {e.timeout:g} s")
            break
        except next_on as e:
            failed.append(f"{name(c)}: {e}")
    raise config.ConfigError.keyed("device.none_started", tried="; ".join(failed))
