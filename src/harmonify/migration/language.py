"""The language of a migration: the one harmonify had when the migration was made, kept in its record, so one
feature list never holds two. The AI writes its words to the app's owner in it, and the report is in it alone. A
migration made before the field gets English goals and its report in harmonify's language now, with the AI's words
translated into Chinese (migration.translation)."""

from __future__ import annotations

from pathlib import Path

from harmonify import config, messages
from harmonify.migration import layout
from harmonify.migration.layout import Migration

PKG = Path(__file__).resolve().parents[1]  # src/harmonify
KNOWN = ("en", "zh")


def recorded(m: Migration) -> str:
    """The migration's language, "" for one made before the field (or an unreadable record)."""
    try:
        chosen = layout.open(m.folder)[1].get("language")
    except config.ConfigError:
        return ""
    return chosen if chosen in KNOWN else ""


def report(m: Migration) -> str:
    """The report's one language."""
    return recorded(m) or messages.language()


def translated(m: Migration) -> bool:
    """Whether the report needs the AI's words translated: a Chinese report of a migration whose AI wrote English."""
    return not recorded(m) and report(m) == "zh"


def goal(m: Migration, file: str = "goal-language.md") -> str:
    """The section `file` (in agent/) adds to a goal of a migration made with Chinese chosen, else ""."""
    return (PKG / "agent" / file).read_text(encoding="utf-8") if recorded(m) == "zh" else ""
