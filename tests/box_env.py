"""Shared by every route's test: a box's environment differs from the one main gives the same tool only by the
written list, box.DIFFERENCES."""

from __future__ import annotations

import os
from collections.abc import Mapping

from harmonify.system import box


def pair(main: Mapping[str, str], policy: box.Policy) -> tuple[dict[str, str], dict[str, str]]:
    """(the boxed environment on this OS, main's for the same tool)."""
    return box.environment(policy), dict(main)


def differences(boxed: Mapping[str, str], main: Mapping[str, str],
                also: Mapping[str, str] = {}) -> dict[str, tuple[str | None, str | None]]:
    """Each name whose value differs beyond box.DIFFERENCES and `also`, as (main's value, the box's); names compared
    as the OS compares them (Windows: in any case)."""
    fold = str.upper if os.name == "nt" else str
    a, b = {fold(k): v for k, v in main.items()}, {fold(k): v for k, v in boxed.items()}
    # Build boxes omit MSYS; standard Codex commands may keep main's PATH unchanged.
    if os.name == "nt" and "PATH" in a and a.get("PATH") != b.get("PATH"):
        a["PATH"] = box.without_msys(a["PATH"])
    extra = {fold(k) for k in also}
    return {k: (a.get(k), b.get(k)) for k in sorted(a.keys() | b.keys())
            if a.get(k) != b.get(k) and not box.difference(k) and k not in extra}


def check(boxed: Mapping[str, str], main: Mapping[str, str], also: Mapping[str, str] = {},
          keep_secrets: bool = False) -> None:
    """`boxed` is `main` but for the written list, with no secret-looking value of main's (unless `keep_secrets`: a
    build's repository logins) and none of the user's proxies."""
    wrong = differences(boxed, main, also)
    assert not wrong, f"the box's environment differs from main's outside box.DIFFERENCES: {wrong}"
    for k, v in main.items():
        kind = box.difference(k)
        if kind == "secrets" and not keep_secrets or kind == "proxy":
            assert boxed.get(k) != v, f"{k}: main's value reached the box ({kind})"
