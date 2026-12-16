"""The app's own name and version must replace the template's markers before a migration counts as done."""

from __future__ import annotations

import re
from pathlib import Path

MARKER = "HARMONIFY_SET_THIS"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:  # missing or moved: agents may move strings; only a marker counts
        return ""


def template_values_left(migrated: Path) -> list[str]:
    """The template values still in `migrated` (the app name and label, versionCode, versionName)."""
    left = []
    if any(MARKER in _read(migrated / f) for f in ("AppScope/resources/base/element/string.json",
                                                    "entry/src/main/resources/base/element/string.json")):
        left.append("app name / ability label (string.json)")
    app = _read(migrated / "AppScope/app.json5")
    if re.search(r'["\']?versionCode["\']?\s*:\s*0\b', app):
        left.append("versionCode (AppScope/app.json5)")
    if re.search(r'["\']?versionName["\']?\s*:\s*["\']0\.0\.0["\']', app):
        left.append("versionName (AppScope/app.json5)")
    return left
