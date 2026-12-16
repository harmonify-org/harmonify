"""Claude Code's own account errors and their known fixes, as data that harmonify.migration.endings matches a round's
end against. The sets are values of the `error` field of Claude Code's assistant messages (the Agent SDK's
SDKAssistantMessageError); the patterns are Claude Code's own words, never the agent's."""

from __future__ import annotations

import re

LOGGED_OUT = {"authentication_failed", "oauth_org_not_allowed"}
PLAN = {"billing_error", "account_on_hold"}
USAGE = {"rate_limit"}  # a 429 against the plan's quota: a usage limit, even without its rate-limit event
OVERLOADED = {"overloaded"}  # a 529: the API is at capacity
SERVER = {"server_error"}  # also no connection or a TLS failure: only SERVER_TEXT's status codes count as the API down

# a failed result's text: "Not logged in · Please run /login", "Login expired · Please run /login"
LOGGED_OUT_TEXT = re.compile(r"Not logged in|Login expired|Please run /login")
# a failed result naming the plan's limit ("You've hit your weekly limit · resets …", a spend limit) without the
# rate-limit event; never a context or token limit
LIMIT_TEXT = re.compile(r"\b(?:usage|session|weekly|daily|monthly|spend(?:ing)?|plan|credit)\s+limit\b", re.I)
# a server_error message for the API itself down: "API Error: 529 Overloaded…", "API Error: 500 Internal server error…"
SERVER_TEXT = re.compile(r"API Error: 5\d\d\b")

# API-key mode's endings, in Claude Code's own words (its error reference, code.claude.com/docs/en/errors):
# a refused key; credit used up; a model this login can't use (retired, not on the plan, restricted)
KEY_REFUSED_TEXT = re.compile(r"Invalid API key|Your organization has disabled API key authentication")
CREDIT_TEXT = re.compile(r"Credit balance is too low")
MODEL_TEXT = re.compile(r"is not a recognized model id|\bModel \S.* not found|Couldn't confirm model|There's an issue "
                        r"with the selected model|is not available with the Claude \S+ plan|does not support this model"
                        r"|is restricted by your organization|organization restricts model selection")

# the AI tool's error -> the command that fixes it
FIXES = (
    (re.compile(r"unknown option", re.I), "claude update"),  # a flag this Claude Code version doesn't know
)


def fix(text: str) -> str:
    """The known fix for an error text, or ""."""
    return next((command for pattern, command in FIXES if pattern.search(text)), "")
