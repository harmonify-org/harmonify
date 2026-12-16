"""The terminal bell and one desktop notification per event (setting `notifications`). An event is an id such as
"pause:<id>" or "end": the same id again does nothing, so a wait that checks every few seconds never repeats it."""

from __future__ import annotations

from harmonify import config, terminal
from harmonify.messages import t
from harmonify.migration import log
from harmonify.migration.activity import State
from harmonify.system import notify

LOG = log.logger("loop")


def attention(state: State | None, event: str, key: str, **params: object) -> None:
    """Rings and notifies once for `event`. `state` is None before the live screen opens; then the bell is written
    at once. Never raises."""
    try:
        if state is not None:
            if event in state.attended:
                return
            state.attended.add(event)  # before the setting: turning it on mid-pause doesn't repeat this event
        if config.get("notifications")[0] != "on":
            return
        title, body, live = t("notify.title"), t(key, **params), getattr(state, "live", None)
        note = notify.sequence(title, body)  # macOS: the terminal shows it, written with the bell
        live.bell(note) if live is not None else terminal.bell(note)  # type: ignore[attr-defined]
        notify.send(title, body)
    except (Exception, config.ConfigError) as e:  # ConfigError is a SystemExit: a broken config.json
        LOG.warning(f"attention for {event}: {e!r}")
