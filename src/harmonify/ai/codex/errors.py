"""Codex's own account errors and the known fixes, as data: what harmonify.migration.endings matches a round's end
against. The texts are Codex's own words at the tested version (codex-rs/protocol/src/error.rs and
login/src/auth/manager.rs); they arrive only in `turn.failed` and `error` events, which Codex writes, never the agent.
Matched case-insensitively."""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

# (pattern, ending); the first match wins. "Selected model is at capacity" is not a model error (a crash, retried)
ACCOUNT = (
    (re.compile(r"You[’']ve hit your usage limit", re.I), "usage-limit"),
    (re.compile(r"Your workspace is out of credits|You hit your spend cap|Quota exceeded\. Check your plan and "
                r"billing details", re.I), "credit"),
    (re.compile(r"To use Codex with your ChatGPT plan, upgrade to Plus", re.I), "plan-limit"),
    (re.compile(r"Your access token could not be refreshed|Please log out and sign in again|Please sign in again"
                r"|Not logged in|unexpected status 401", re.I), "logged-out"),
    (re.compile(r"model[^\n]{0,80}(?:not found|does not exist|is not supported)|unknown model", re.I),
     "model-unavailable"),
)
# the service busy or down for now (Codex's words for a 5xx or an overloaded model): waited out like the network
BUSY = re.compile(r"experiencing high demand|Selected model is at capacity|service is temporarily unavailable"
                  r"|server is overloaded", re.I)
# Codex's own retry notice ("Reconnecting... 2/5 (<the error it retries>)"): never an ending, whatever it quotes
RETRY = re.compile(r"\s*Reconnecting\.\.\.", re.I)
# its parts: the attempt and the limit (none while it waits for the network) and the error it retries, if said
NOTICE = re.compile(r"\s*Reconnecting\.\.\.\s*(?:(\d+)/(\d+))?[^(]*(?:\((.*)\))?\s*$", re.I | re.S)
STATUS = re.compile(r"status:?\s*(\d{3}\b[^,;)]*)", re.I)  # the service's HTTP answer the error quotes
# a field --strict-config refuses: its own stop (end.codex_config), not the crash loop
CONFIG = re.compile(r"unknown configuration field `?([^`\s]+)`?", re.I)
# the AI tool's error -> the command that fixes it
FIXES = (
    (re.compile(r"unexpected argument", re.I), "codex update"),  # a flag this Codex version doesn't know
)
# "Try again at 3:05 PM." / "… or try again at 3:05 PM." (today) / "Try again at Oct 26th, 2026 3:05 PM."
RESET = re.compile(r"try again at (?:(?P<mon>[A-Z][a-z]{2,8})\.? (?P<day>\d{1,2})(?:st|nd|rd|th)?, (?P<year>\d{4}) )?"
                   r"(?P<h>\d{1,2}):(?P<m>\d{2})\s*(?P<ap>[AP]M)", re.I)


def match(text: str) -> str | None:
    """The account ending Codex's error `text` names, or None."""
    return next((kind for pattern, kind in ACCOUNT if pattern.search(text)), None)


def resets_at(text: str, now: float | None = None) -> float | None:
    """The reset time a usage-limit message gives, in local time (epoch seconds); None for any other form (the
    10-minute wait then applies). A time-only form earlier than now is tomorrow's."""
    found = RESET.search(text)
    if not found:
        return None
    hour = int(found["h"]) % 12 + (12 if found["ap"].upper() == "PM" else 0)
    try:
        if found["year"]:
            day = datetime.strptime(f"{found['mon'][:3].title()} {found['day']} {found['year']}", "%b %d %Y")
        else:
            day = datetime.fromtimestamp(time.time() if now is None else now)
        when = day.replace(hour=hour, minute=int(found["m"]), second=0, microsecond=0)
    except ValueError:
        return None
    if not found["year"] and when.timestamp() < (time.time() if now is None else now) - 60:
        when += timedelta(days=1)
    return when.timestamp()


def fix(text: str) -> str:
    """The known fix for an error text, or ""."""
    return next((command for pattern, command in FIXES if pattern.search(text)), "")
