"""The "Needs you" list: what the AI wrote under `## Needs you` in JOURNAL.md, and how many feature rows are `blocked`
for a login, masked, cleaned and cut for the end screen and the report. Only reads."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from harmonify import masking
from harmonify.migration.activity import ITEM, journal, needs_you
from harmonify.migration import features
from harmonify.migration.layout import Migration
from harmonify.messages import FORMAT

WAITING = ("agc", "account", "backend")  # the blocked categories that wait for someone
SHOWN = 12  # lines; the rest is "and N more"
WIDTH = 160  # characters per line
# an ANSI escape (CSI, OSC, or ESC and one character), then any other control or bidi/format character
CONTROL = re.compile(rf"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|.?)|[\x00-\x1f\x7f-\x9f{FORMAT}]")
# `blocked`, a separator, maybe an `account:` category, then `login` (or the older `no test account`) as its reason:
# "blocked: login", "blocked (login, no test account)", "blocked: account: login"
LOGIN = re.compile(r"(?<![\w-])blocked[\s*_`]*[:(—–-][\s*_`]*(?:account[\s*_`]*:[\s*_`]*)?"
                   r"(?:login|no test account)(?![\w-])", re.IGNORECASE)


def _clean(text: str, width: int) -> str:
    """Masked before and after removing control characters (an escape inside a secret can split it), then cut to
    `width` with "…" at a word boundary in the last fifth, else hard: a cut can't leave half a secret."""
    mask = masking.active()
    text = CONTROL.sub(lambda c: " " if c[0].isspace() else "", mask.text(text))
    text = mask.text(" ".join(text.split()))
    if len(text) <= width:
        return text
    head = text[:width]
    space = head.rfind(" ")  # Chinese has few spaces: one before the last fifth would cut most of the line away
    return (head[:space] if space >= width * 4 // 5 else head[:-1]) + "…"


def from_journal(work: Path, width: int = WIDTH) -> tuple[list[str], int]:
    """The section's items, cleaned and cut: (the first SHOWN, how many more)."""
    lines = journal(work)
    items = [text for i in needs_you(lines)
             if (item := ITEM.match(lines[i])) and (text := _clean(lines[i][item.end():], width))]
    return items[:SHOWN], max(0, len(items) - SHOWN)


def login_gated(m: Migration) -> int:
    try:
        rows = features.load(m.data)["rows"]
    except OSError:
        return 0
    return sum(1 for r in rows if r["state"] == "blocked" and LOGIN.search("blocked: " + r["reason"]))


def waiting(m: Migration) -> dict[str, list[tuple[str, int, str, list[tuple[str, str]]]]]:
    """The blocked rows that wait for someone, by category: (what they wait for, how many rows, the AI's why for
    most of them, each row's feature name and own why), the most rows first. `account` rows name the key or ID they
    wait for, or nothing when written before kinds. Rows behind a login are left out (`login_gated` counts them)."""
    try:
        rows = features.load(m.data)["rows"]
    except OSError:
        return {}
    found: dict[tuple[str, str], Counter[tuple[str, str]]] = {}
    named: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for r in rows:
        reason = str(r.get("reason", ""))
        category = features._category(r) if r["state"] == "blocked" else ""
        if category in WAITING and not LOGIN.search("blocked: " + reason):
            reason = masking.active().text(reason)  # whole, before it is cut: a secret can hold the ": " of the cut
            name, why = features.blocked_name(reason), features.blocked_why(reason)
            # the mask took the cut: no name is guessed from the rest
            if (category in features.NAMED or features.account_kind(r) == "key") and not name:  # the row's kind, unmasked
                name, why = "******", ""
            found.setdefault((category, name.casefold() or why), Counter())[name, why] += 1
            named.setdefault((category, name.casefold() or why), []).append((str(features.original(r)["name"]), why))
    out: dict[str, list[tuple[str, int, str, list[tuple[str, str]]]]] = {}
    for key, whys in sorted(found.items(), key=lambda g: (WAITING.index(g[0][0]), -g[1].total())):
        name, why = whys.most_common(1)[0][0]
        out.setdefault(key[0], []).append((name, whys.total(), why, named[key]))
    return out
