"""The app's anchors: the platform's extractor, run in an isolated child killed at its time limit, and the compact
ANCHORS.txt the list passes read."""

from __future__ import annotations

import json
import posixpath
import subprocess
import sys
import time
from pathlib import Path

from harmonify.android import anchors as android
from harmonify.ios import anchors as ios
from harmonify.migration import log

LOG = log.logger("loop")


def _empty() -> dict:
    return {"version": 1, "screens": [], "units": [], "dropped": {}, "cut": False}


def _aborted() -> dict:
    return {**_empty(), "aborted": True}


def _platform(source: Path, platform: str | None, deadline: float) -> str | None:
    """`platform` (the record's) when `source` holds such an app; for an older record without it, Android, else iOS.
    A folder holding both apps is read as the record says. TimeoutError past `deadline`."""
    for name, holds in (("android", android.is_android), ("ios", ios.is_ios)):
        if platform in (None, name) and holds(source, deadline):
            return name
    return None


def extract(source: Path, timeout: float = 120, module: str | None = None, platform: str | None = None,
            target: tuple[str, str] | None = None) -> dict:
    """The anchors of the app in `source`, from `python -I -m module <source> [<project> <target>]` printing JSON. No
    anchors for a source this can't recognise; the aborted set (logged) when the child times out, fails or prints
    something else. Never raises."""
    deadline = time.monotonic() + timeout
    try:
        found = _platform(source, platform, deadline)
    except TimeoutError:
        LOG.error(f"anchor extraction gave none for this migration (no answer within {timeout:g} s)")
        return _aborted()
    except OSError:
        found = None
    if found is None:
        return _empty()
    module = module or f"harmonify.{found}.anchors"
    try:
        r = subprocess.run([sys.executable, "-I", "-m", module, str(source), *(target or ())],
                           stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=max(deadline - time.monotonic(), 0.001))
    except subprocess.TimeoutExpired:
        why = f"no answer within {timeout:g} s"
    except OSError as e:
        why = repr(e)
    else:
        if r.returncode:
            why = f"exit {r.returncode}: " + (r.stderr.decode(errors="replace").strip().splitlines() or [""])[-1]
        else:
            try:
                got = json.loads(r.stdout)
            except ValueError:
                got = None
            if isinstance(got, dict) and got.get("version") == 1 and isinstance(got.get("units"), list) \
                    and isinstance(got.get("screens"), list):
                return got
            why = "its output wasn't an anchor set"
    LOG.error(f"anchor extraction gave none for this migration ({why})")
    return _aborted()


def text(anchors: dict, only: set[str] | None = None, per_row: int = 3) -> str:
    """ANCHORS.txt: the common folder, then one header per screen and one line per unit (label in quotes, else its
    name; a unit in another file than its screen's adds the path); units no screen owns under `## shared`. `only`
    keeps those unit ids and their screens. A big app's grain (`per_row` over 3) adds each screen's row count to its
    header."""
    screens = {s["id"]: s for s in anchors.get("screens", [])}
    groups: dict[str, list[dict]] = {}
    for u in anchors.get("units", []):
        if only is None or u["id"] in only:
            groups.setdefault(u["screen"] if u["screen"] in screens else "shared", []).append(u)
    order = [sid for sid in screens if sid in groups] + (["shared"] if "shared" in groups else [])
    files = [screens[sid]["file"] for sid in order if sid in screens] + [u["file"] for us in groups.values() for u in us]
    try:
        common = posixpath.commonpath([posixpath.dirname(f) for f in files]) if files else ""
    except ValueError:
        common = ""
    cut = len(common) + 1 if common else 0
    lines = [f"source: {common or '.'}"]
    for sid in order:
        screen = screens.get(sid)
        rows = -(-len(groups[sid]) // per_row)
        plan = f" about {rows} row{'s' if rows != 1 else ''}" if screen and per_row > 3 else ""
        lines.append(f"## {sid} {screen['name']} ({screen['file'][cut:]}){plan}" if screen else "## shared")
        for u in groups[sid]:
            what = '"' + u["label"].replace('"', "'") + '"' if u.get("label") else u["name"]
            path = "" if screen and u["file"] == screen["file"] else " " + u["file"][cut:]
            lines.append(f"{u['id']} {u['kind']} {what} :{u['line']}{path}")
    return "\n".join(lines) + "\n"
