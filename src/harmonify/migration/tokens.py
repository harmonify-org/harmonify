"""A migration's token counts by session, read from the small counts files beside each stream (never the streams
themselves), so the live screen can ask often. A file that can't be read counts nothing: never a wrong number."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from harmonify.migration.layout import Migration
from harmonify.system import files

NAME = re.compile(r"(?:(\d+)|build-(\d+)|(.+))\.usage\.json")
KINDS = ("round", "build", "list", "check", "translate", "resort", "other")
PREFIX = {"inventory-": "list", "inspect-": "check", "translate-": "translate", "resort-": "resort"}  # the other sessions' stream names
MAX = 1 << 20  # bytes: a counts file is a few hundred


@dataclass(frozen=True)
class Session:
    kind: str  # one of KINDS: a round, a build-fix round, a feature list pass, the code check, a translation, a
    # fix's re-sort
    n: int  # a round's or a build-fix round's number; 0 for the others
    input: int  # new text read, without the cache's
    output: int
    cache_read: int
    cache_write: int
    running: bool = False

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write


def sessions(m: Migration) -> list[Session]:
    """Every session with counts, the rounds first in their order."""
    out = []
    try:
        names = sorted(e.name for e in os.scandir(m.sessions))
    except OSError:
        return []
    for name in names:
        if not (found := NAME.fullmatch(name)):
            continue
        try:
            d = json.loads(files.read_beneath(m.sessions, name, MAX) or b"")
            counts = [d[k] for k in ("input", "cached", "cache_write", "output")]
        except (OSError, ValueError, RecursionError, KeyError, TypeError):
            continue
        if not all(type(v) is int and v >= 0 for v in counts) or counts[1] > counts[0]:
            continue
        kind, n = ("round", int(found[1])) if found[1] else ("build", int(found[2])) if found[2] else \
            (next((k for p, k in PREFIX.items() if found[3].startswith(p)), "other"), 0)
        out.append(Session(kind, n, counts[0] - counts[1], counts[3], counts[1], counts[2], d.get("running") is True))
    return sorted(out, key=lambda s: (KINDS.index(s.kind), s.n))
